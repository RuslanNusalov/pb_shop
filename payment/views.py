import hashlib
import logging
from decimal import Decimal

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from orders.models import Order
from payment.receipt import build_receipt, receipt_for_signature, receipt_raw_json
from payment.utils import generate_signature

from .models import Payment

logger = logging.getLogger(__name__)


# =============================================================================
# СТРАНИЦА ОПЛАТЫ
# =============================================================================

@login_required(login_url='users:login')
def payment_instructions(request, order_id):
    """
    Страница с формой оплаты заказа через Robokassa.
    POST-форма (требование Robokassa для передачи Receipt).
    """
    # 1. Заказ должен принадлежать текущему пользователю
    order = get_object_or_404(Order, pk=order_id, user=request.user)

    # 2. Проверка статуса — только pending можно оплатить
    if order.status != 'pending':
        messages.error(
            request,
            f'Заказ #{order.pk} нельзя оплатить (статус: {order.get_status_display()})'
        )
        return redirect('orders:order_detail', order_id=order.pk)

    # 3. Проверка срока оплаты
    if order.expires_at and order.expires_at < timezone.now():
        messages.error(request, f'Срок оплаты заказа #{order.pk} истёк')
        order.status = 'expired'
        order.save(update_fields=['status'])
        return redirect('orders:order_detail', order_id=order.pk)

    # 4. Проверка наличия товаров
    if not order.items.exists():
        messages.error(request, f'Заказ #{order.pk} не содержит товаров')
        return redirect('orders:order_detail', order_id=order.pk)

    out_sum = str(order.total)
    inv_id = str(order.pk)

    # 5. Формируем Receipt
    receipt = build_receipt(order)

    if receipt:
        # Сырой JSON — в скрытое поле формы (браузер сам закодирует при POST)
        receipt_field_value = receipt_raw_json(receipt)
        # URL-кодированный JSON — ТОЛЬКО для расчёта подписи
        receipt_sig_part = receipt_for_signature(receipt)
        signature_value = (
            f"{settings.ROBOKASSA_LOGIN}:{out_sum}:{inv_id}:"
            f"{receipt_sig_part}:{settings.ROBOKASSA_PASSWORD1}"
        )
        logger.debug(f"🧾 Receipt sig string: {signature_value[:200]}...")
        logger.debug(f"🧾 Receipt raw len={len(receipt_field_value)}, enc len={len(receipt_sig_part)}")
    else:
        receipt_field_value = None
        signature_value = (
            f"{settings.ROBOKASSA_LOGIN}:{out_sum}:{inv_id}:"
            f"{settings.ROBOKASSA_PASSWORD1}"
        )

    signature = hashlib.sha256(signature_value.encode('utf-8')).hexdigest()

    context = {
        'order': order,
        'payment_url': settings.ROBOKASSA_BASE_URL,
        'merchant_login': settings.ROBOKASSA_LOGIN,
        'out_sum': out_sum,
        'inv_id': inv_id,
        'signature': signature,
        'receipt_field_value': receipt_field_value,  # сырой JSON
        'success_url': 'https://spbpb.ru/payment/success/',
        'fail_url': 'https://spbpb.ru/payment/fail/',
        'result_url': 'https://spbpb.ru/payment/robokassa/result/',
        'is_test': '1' if getattr(settings, 'ROBOKASSA_TEST_MODE', False) else '0',
    }

    return render(request, 'payment/instructions.html', context)


# =============================================================================
# RESULT URL — вебхук от Robokassa (серверный callback)
# =============================================================================

@csrf_exempt
@require_POST
def robokassa_result(request):
    """
    ResultURL — обработчик вебхука от Robokassa об успешной оплате.
    Отвечает ТОЛЬКО за обработку платежа.
    """
    out_sum = request.POST.get('OutSum', '')
    inv_id = request.POST.get('InvId', '')
    signature = request.POST.get('SignatureValue', '')

    # Собираем Shp_ параметры (если Robokassa их передаст)
    shp_params = {k: v for k, v in request.POST.items() if k.startswith('Shp_')}

    # 1. Проверка подписи (Пароль #2 для ResultURL)
    expected_signature = generate_signature(
        out_sum, inv_id, settings.ROBOKASSA_PASSWORD2,
        is_out=False, shp=shp_params
    )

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
    try:
        if Decimal(out_sum) != order.total:
            logger.error(
                f"❌ Неверная сумма для заказа #{inv_id}: "
                f"ожидалось {order.total}, получено {out_sum}"
            )
            return HttpResponse('bad sum')
    except (ValueError, TypeError):
        logger.error(f"❌ Некорректная сумма OutSum={out_sum}")
        return HttpResponse('bad sum')

    # 4. Обновление статуса заказа (только если ещё не оплачен)
    if order.status != 'paid':
        order.status = 'paid'
        order.paid_at = timezone.now()
        order.save(update_fields=['status', 'paid_at'])

        # Очистка корзины
        if order.cart:
            try:
                order.cart.items.all().delete()
                order.cart.promo_code = None
                order.cart.promo_discount = Decimal('0.00')
                order.cart.save(update_fields=['promo_code', 'promo_discount'])
                logger.info(f"🗑️ Корзина очищена после оплаты заказа #{order.pk}")
            except Exception as e:
                logger.error(f"⚠️ Ошибка очистки корзины после оплаты #{order.pk}: {e}")

        logger.info(f"✅ Заказ #{order.pk} оплачен на сумму {out_sum} ₽")

        # 5. Создание/обновление записи Payment
        payment, _ = Payment.objects.get_or_create(
            order=order,
            defaults={
                'robokassa_invoice_id': f"PB-{order.pk}",
                'amount': order.total,
            }
        )
        payment.status = 'paid'
        payment.paid_at = timezone.now()
        payment.payment_method = request.POST.get('PaymentMethod', '')
        payment.save()

        # 6. Отправка в доставку
        from orders.services import send_order_to_delivery
        delivery_result = send_order_to_delivery(order)

        if not delivery_result.get('success') and not delivery_result.get('skipped'):
            logger.warning(
                f"⚠️ Заказ #{order.pk} оплачен, но не отправлен в доставку: "
                f"{delivery_result.get('error')}"
            )

    # 7. Отвечаем Robokassa OK
    return HttpResponse(f'OK{inv_id}')


# =============================================================================
# SUCCESS URL — клиент после успешной оплаты
# =============================================================================

@login_required
@require_POST
def payment_success(request):
    """
    SuccessURL — сюда Robokassa перенаправляет клиента после успешной оплаты.
    Метод POST (согласно настройкам в ЛК Robokassa).
    """
    out_sum = request.POST.get('OutSum', '')
    inv_id = request.POST.get('InvId', '')
    signature = request.POST.get('SignatureValue', '')

    shp_params = {k: v for k, v in request.POST.items() if k.startswith('Shp_')}

    if not inv_id or not signature:
        messages.error(request, 'Неверные параметры оплаты.')
        return redirect('main:index')

    # Проверка подписи (Пароль #3 для SuccessURL)
    expected_signature = generate_signature(
        out_sum, inv_id, settings.ROBOKASSA_PASSWORD3,
        is_out=False, shp=shp_params
    )

    if expected_signature.upper() != signature.upper():
        logger.error(f"⚠️ Неверная подпись на SuccessURL для InvId={inv_id}")
        messages.error(request, 'Ошибка верификации платежа.')
        return redirect('main:index')

    # Поиск заказа
    shp_order_id = shp_params.get('Shp_order_id', inv_id)
    try:
        order = Order.objects.get(pk=shp_order_id)
    except Order.DoesNotExist:
        logger.error(f"❌ Заказ #{shp_order_id} не найден на SuccessURL")
        messages.error(request, 'Заказ не найден.')
        return redirect('main:index')

    # Проверка прав
    if order.user != request.user and not request.user.is_staff:
        return HttpResponse('Доступ запрещён', status=403)

    # Если заказ уже оплачен — редирект на детали
    if order.status == 'paid':
        messages.success(request, f'Заказ №{order.pk} успешно оплачен!')
        return redirect('orders:order_detail', order_id=order.pk)

    # Если заказ отменён или просрочен
    if order.status in ('cancelled', 'expired'):
        messages.warning(
            request,
            f'Заказ №{order.pk} был {order.get_status_display().lower()}.'
        )
        return redirect('orders:order_detail', order_id=order.pk)

    # Заказ ещё pending (webhook ещё не дошёл) — показываем страницу ожидания
    context = {
        'inv_id': inv_id,
        'out_sum': out_sum,
        'order': order,
        'is_valid': True,
    }
    return render(request, 'payment/success.html', context)


# =============================================================================
# FAIL URL — клиент при неуспешной оплате
# =============================================================================

@login_required
@require_POST
def payment_fail(request):
    """
    FailURL — сюда Robokassa перенаправляет клиента при неуспешной оплате.
    Метод POST (согласно настройкам в ЛК Robokassa).
    """
    out_sum = request.POST.get('OutSum', '')
    inv_id = request.POST.get('InvId', '')
    signature = request.POST.get('SignatureValue', '')

    if not inv_id:
        messages.error(request, 'Неверные параметры оплаты.')
        return redirect('main:index')

    # Проверка подписи (если Robokassa её передаёт)
    if signature:
        shp_params = {k: v for k, v in request.POST.items() if k.startswith('Shp_')}
        expected_signature = generate_signature(
            out_sum, inv_id, settings.ROBOKASSA_PASSWORD3,
            is_out=False, shp=shp_params
        )

        if expected_signature.upper() != signature.upper():
            logger.error(f"⚠️ Неверная подпись на FailURL для InvId={inv_id}")
            messages.error(request, 'Ошибка верификации.')
            return redirect('main:index')

    # Поиск заказа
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
        messages.warning(
            request,
            f'Заказ №{order.pk} был {order.get_status_display().lower()}.'
        )
        return redirect('orders:order_detail', order_id=order.pk)

    # Показываем страницу неудачи
    return render(request, 'payment/fail.html', {'order': order})


# =============================================================================
# LEGACY: старые маршруты для обратной совместимости
# =============================================================================

def legacy_payment_instructions(request, order_id):
    """Старый маршрут /orders/<id>/instructions/ → перенаправляет на новый."""
    return redirect('payment:payment_instructions', order_id=order_id)


def legacy_payment_success(request, order_id):
    """Старый маршрут /orders/<id>/success/ → перенаправляет на новый."""
    return redirect('payment:payment_success')


def upload_payment_proof(request, order_id):
    """
    Заглушка для старого маршрута загрузки подтверждения оплаты.
    TODO: Если эта функция была важна — восстановите оригинальный код.
    """
    order = get_object_or_404(Order, pk=order_id)
    return redirect('payment:payment_instructions', order_id=order.pk)


def payment_expired(request, order_id):
    """Страница "Срок оплаты истёк"."""
    order = get_object_or_404(Order, pk=order_id)
    return render(request, 'payment/expired.html', {'order': order})