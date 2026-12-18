import hashlib
import logging
from decimal import Decimal
from urllib.parse import quote

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from orders.models import Order
from payment.receipt import build_receipt, receipt_to_url_param

from .models import Payment
from .robokassa import generate_signature, get_payment_url

logger = logging.getLogger(__name__)



@login_required(login_url='users:login')  # 🔥 Требуется авторизация
def payment_instructions(request, order_id):
    # 🔥 1. Заказ должен принадлежать текущему пользователю
    order = get_object_or_404(Order, pk=order_id, user=request.user)
    
    # 🔥 2. Проверка статуса — только pending можно оплатить
    if order.status != 'pending':
        messages.error(request, f'Заказ #{order.pk} нельзя оплатить (статус: {order.get_status_display()})')
        return redirect('orders:order_detail', order_id=order.pk)
    
    # 🔥 3. Проверка срока оплаты
    if order.expires_at and order.expires_at < timezone.now():
        messages.error(request, f'Срок оплаты заказа #{order.pk} истёк')
        order.status = 'expired'
        order.save(update_fields=['status'])
        return redirect('orders:order_detail', order_id=order.pk)
    
    # 🔥 4. Проверка корзины (на всякий случай)
    if not order.items.exists():
        messages.error(request, f'Заказ #{order.pk} не содержит товаров')
        return redirect('orders:order_detail', order_id=order.pk)
    
    out_sum = str(order.total)
    inv_id = str(order.pk)
    
    # 🔥 Формируем Receipt
    receipt = build_receipt(order)
    receipt_encoded = receipt_to_url_param(receipt) if receipt else None
    
    # 🔥 Подпись С УЧЁТОМ Receipt (если есть)
    if receipt_encoded:
        signature_value = f"{settings.ROBOKASSA_LOGIN}:{out_sum}:{inv_id}:{receipt_encoded}:{settings.ROBOKASSA_PASSWORD1}"
    else:
        signature_value = f"{settings.ROBOKASSA_LOGIN}:{out_sum}:{inv_id}:{settings.ROBOKASSA_PASSWORD1}"
    
    signature = hashlib.md5(signature_value.encode('utf-8')).hexdigest()
    
    # 🔥 POST-форма вместо GET-ссылки (требование Robokassa для Receipt)
    context = {
        'order': order,
        'payment_url': settings.ROBOKASSA_BASE_URL,
        'merchant_login': settings.ROBOKASSA_LOGIN,
        'out_sum': out_sum,
        'inv_id': inv_id,
        'signature': signature,
        'receipt_encoded': receipt_encoded,
        'success_url': request.build_absolute_uri('/payment/success/'),
        'fail_url': request.build_absolute_uri('/payment/fail/'),
        'result_url': request.build_absolute_uri('/payment/robokassa/result/'),
    }
    
    return render(request, 'payment/instructions.html', context)


@csrf_exempt
@require_POST
def robokassa_result(request):
    """
    ResultURL — обработчик вебхука от Robokassa об успешной оплате.
    Отвечает ТОЛЬКО за обработку платежа, не за доставку.
    """
    out_sum = request.POST.get('OutSum', '')
    inv_id = request.POST.get('InvId', '')
    signature = request.POST.get('SignatureValue', '')
    
    # Собираем Shp_ параметры
    shp_params = {k: v for k, v in request.POST.items() if k.startswith('Shp_')}

    # 1. Проверка подписи
    expected_signature = generate_signature(out_sum, inv_id, settings.ROBOKASSA_PASSWORD2, is_out=False, shp=shp_params)
    
    if expected_signature.upper() != signature.upper():
        logger.error(f"❌ Неверная подпись Robokassa для InvId={inv_id}")
        return HttpResponse('bad sign')
    
    # 2. Поиск заказа
    try:
        order = Order.objects.get(pk=inv_id)
    except (Order.DoesNotExist, ValueError):
        logger.error(f"❌ Заказ #{inv_id} не найден")
        return HttpResponse('order not found')
    
    # 3. Проверка суммы
    if Decimal(out_sum) != order.total:
        logger.error(f"❌ Неверная сумма для заказа #{inv_id}: ожидалось {order.total}, получено {out_sum}")
        return HttpResponse('bad sum')
    
    # 4. Обновление статуса заказа
    order.status = 'paid'
    order.save(update_fields=['status'])
    if order.cart:
        try:
            order.cart.items.all().delete()
            order.cart.promo_code = None
            order.cart.promo_discount = Decimal('0.00')
            order.cart.save(update_fields=['promo_code', 'promo_discount'])
            logger.info(f"🗑️ Корзина очищена после оплаты заказа #{order.pk}")
        except Exception as e:
            logger.error(f"⚠️ Ошибка очистки корзины после оплаты #{order.pk}: {e}")
    
    # 5. Создание/обновление записи Payment
    payment, _ = Payment.objects.get_or_create(
        order=order,
        defaults={'robokassa_invoice_id': f"PB-{order.pk}", 'amount': order.total}
    )
    payment.status = 'paid'
    payment.paid_at = timezone.now()
    payment.payment_method = request.POST.get('PaymentMethod', '')
    payment.save()
    
    logger.info(f"✅ Заказ #{order.pk} оплачен на сумму {out_sum} ₽")

    # 6. Отправка в доставку (диспетчер определит провайдера)
    from orders.services import send_order_to_delivery
    delivery_result = send_order_to_delivery(order)
    
    if not delivery_result.get('success') and not delivery_result.get('skipped'):
        # Логируем ошибку, но не блокируем ответ Robokassa
        logger.warning(f"⚠️ Заказ #{order.pk} оплачен, но не отправлен в доставку: {delivery_result.get('error')}")

    # 7. Отвечаем Robokassa, что всё ок
    return HttpResponse(f'OK{inv_id}')


@login_required
@require_GET
def payment_success(request):
    """
    SuccessURL — сюда попадает клиент после успешной оплаты.
    """
    inv_id = request.GET.get('InvId', '')
    out_sum = request.GET.get('OutSum', '')
    signature = request.GET.get('SignatureValue', '')
    
    # Собираем все Shp_ параметры
    shp_params = {k: v for k, v in request.GET.items() if k.startswith('Shp_')}
    
    # Если нет обязательных параметров — редирект на главную
    if not inv_id or not signature:
        messages.error(request, 'Неверные параметры оплаты.')
        return redirect('main:index')
    
    # Проверяем подпись (Password1 для SuccessURL)
    expected_signature = generate_signature(
        out_sum, inv_id, settings.ROBOKASSA_PASSWORD1, 
        is_out=False, shp=shp_params
    )
    
    if expected_signature.upper() != signature.upper():
        logger.error(f"⚠️ Неверная подпись на SuccessURL для InvId={inv_id}")
        messages.error(request, 'Ошибка верификации платежа.')
        return redirect('main:index')
    
    # Ищем заказ
    shp_order_id = shp_params.get('Shp_order_id', inv_id)
    try:
        order = Order.objects.get(pk=shp_order_id)
    except Order.DoesNotExist:
        logger.error(f"❌ Заказ #{shp_order_id} не найден на SuccessURL")
        messages.error(request, 'Заказ не найден.')
        return redirect('main:index')
    
    # Проверка прав: только владелец или админ
    if order.user != request.user and not request.user.is_staff:
        return HttpResponse('Доступ запрещён', status=403)
    
    # Если заказ уже оплачен — просто показываем страницу заказа
    if order.status == 'paid':
        messages.success(request, f'Заказ №{order.pk} успешно оплачен!')
        return redirect('orders:order_detail', order_id=order.pk)
    
    # Если заказ отменён или просрочен
    if order.status in ('cancelled', 'expired'):
        messages.warning(request, f'Заказ №{order.pk} был {order.get_status_display().lower()}.')
        return redirect('orders:order_detail', order_id=order.pk)
    
    # Если заказ ещё в статусе pending (Robokassa ещё не прислал webhook)
    # Показываем страницу успеха, но ждём обновления статуса
    context = {
        'inv_id': inv_id,
        'out_sum': out_sum,
        'order': order,
        'is_valid': True,
    }
    
    return render(request, 'payment/success.html', context)


@login_required
@require_GET
def payment_fail(request):
    """
    FailURL — сюда попадает клиент, если оплата не прошла.
    """
    inv_id = request.GET.get('InvId', '')
    out_sum = request.GET.get('OutSum', '')
    signature = request.GET.get('SignatureValue', '')
    
    # Если нет параметров — редирект на главную
    if not inv_id:
        messages.error(request, 'Неверные параметры оплаты.')
        return redirect('main:index')
    
    # 🔥 ПРОВЕРКА ПОДПИСИ (если Robokassa её передаёт)
    if signature:
        shp_params = {k: v for k, v in request.GET.items() if k.startswith('Shp_')}
        expected_signature = generate_signature(
            out_sum, inv_id, settings.ROBOKASSA_PASSWORD1, 
            is_out=False, shp=shp_params
        )
        
        if expected_signature.upper() != signature.upper():
            logger.error(f"⚠️ Неверная подпись на FailURL для InvId={inv_id}")
            messages.error(request, 'Ошибка верификации.')
            return redirect('main:index')
    
    # Ищем заказ
    try:
        order = Order.objects.get(pk=inv_id)
    except Order.DoesNotExist:
        logger.error(f"❌ Заказ #{inv_id} не найден на FailURL")
        messages.error(request, 'Заказ не найден.')
        return redirect('main:index')
    
    # Проверка прав
    if order.user != request.user and not request.user.is_staff:
        return HttpResponse('Доступ запрещён', status=403)
    
    # Если заказ уже оплачен (клиент случайно нажал "Назад")
    if order.status == 'paid':
        messages.success(request, f'Заказ №{order.pk} уже успешно оплачен!')
        return redirect('orders:order_detail', order_id=order.pk)
    
    # Если заказ отменён или просрочен
    if order.status in ('cancelled', 'expired'):
        messages.warning(request, f'Заказ №{order.pk} был {order.get_status_display().lower()}.')
        return redirect('orders:order_detail', order_id=order.pk)
    
    # Показываем страницу неудачи
    return render(request, 'payment/fail.html', {'order': order})

# ==========================================
# LEGACY: старые views для обратной совместимости
# ==========================================

def legacy_payment_instructions(request, order_id):
    """
    Старый маршрут /orders/<id>/instructions/ — перенаправляет на новый.
    """
    return redirect('payment:payment_instructions', order_id=order_id)


def legacy_payment_success(request, order_id):
    """
    Старый маршрут /orders/<id>/success/ — перенаправляет на новый.
    """
    return redirect('payment:payment_success')


def upload_payment_proof(request, order_id):
    """
    Заглушка для старого маршрута загрузки подтверждения оплаты.
    TODO: Если эта функция была важна — восстановите оригинальный код.
    """
    order = get_object_or_404(Order, pk=order_id)
    # Временно просто редиректим на страницу инструкций
    return redirect('payment:payment_instructions', order_id=order.pk)


def payment_expired(request, order_id):
    """
    Страница "Срок оплаты истёк".
    """
    order = get_object_or_404(Order, pk=order_id)
    return render(request, 'payment/expired.html', {'order': order})
