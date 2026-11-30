import logging
from decimal import Decimal

from django.conf import settings
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from orders.models import Order

from .models import Payment
from .robokassa import generate_signature, get_payment_url

logger = logging.getLogger(__name__)


# ==========================================
# ROBOKASSA: основные views
# ==========================================

def payment_instructions(request, order_id):
    """
    Страница с инструкциями по оплате и кнопкой "Перейти к оплате".
    Сюда редиректит checkout после создания заказа.
    """
    order = get_object_or_404(Order, pk=order_id)
    
    # Проверка прав: либо владелец заказа, либо админ
    if request.user.is_authenticated and order.user != request.user and not request.user.is_staff:
        return HttpResponse('Доступ запрещён', status=403)
    
    # Создаём или получаем запись об оплате
    payment, created = Payment.objects.get_or_create(
        order=order,
        defaults={
            'robokassa_invoice_id': f"PB-{order.pk}",
            'amount': order.total,
        }
    )
    
    payment_url = get_payment_url(order)
    
    return render(request, 'payment/instructions.html', {
        'order': order,
        'payment': payment,
        'payment_url': payment_url,
    })


@csrf_exempt
@require_POST
def robokassa_result(request):
    """ResultURL — сюда Robokassa шлёт POST-уведомление об успешной оплате."""
    
    # 🔥 ЛОГИРУЕМ ПАРОЛИ, чтобы увидеть, какие реально используются
    print(f"🔐 PASSWORD1 из settings: '{settings.ROBOKASSA_PASSWORD1}'")
    print(f"🔐 PASSWORD2 из settings: '{settings.ROBOKASSA_PASSWORD2}'")
    
    out_sum = request.POST.get('OutSum', '')
    inv_id = request.POST.get('InvId', '')
    signature = request.POST.get('SignatureValue', '')
    
    # Собираем все Shp_ параметры
    shp_params = {}
    for key, value in request.POST.items():
        if key.startswith('Shp_'):
            shp_params[key] = value
    
    shp_order_id = shp_params.get('Shp_order_id', '')
    
    print(f"🔔 ROBOKASSA RESULT: OutSum={out_sum}, InvId={inv_id}, Shp_order_id={shp_order_id}")
    print(f"📦 Все Shp параметры: {shp_params}")
    
    # Если Shp_order_id пустой, используем InvId
    order_id_to_find = shp_order_id if shp_order_id else inv_id
    
    # Проверяем подпись
    expected_signature = generate_signature(
        out_sum, inv_id, settings.ROBOKASSA_PASSWORD2, 
        is_out=False, shp=shp_params
    )
    
    print(f"🔐 Ожидаемая подпись: {expected_signature}")
    print(f"🔐 Полученная подпись: {signature}")
    
    if expected_signature.upper() != signature.upper():
        print(f"❌ Неверная подпись Robokassa!")
        return HttpResponse('bad sign')
    
    # Находим заказ (используем order_id_to_find)
    try:
        order = Order.objects.get(pk=order_id_to_find)
    except (Order.DoesNotExist, ValueError):
        print(f"❌ Заказ #{order_id_to_find} не найден")
        return HttpResponse('order not found')
    
    # Проверяем сумму
    if Decimal(out_sum) != order.total:
        print(f"❌ Неверная сумма! Ожидалось: {order.total}, получено: {out_sum}")
        return HttpResponse('bad sum')
    
    # Обновляем статус
    order.status = 'paid'
    order.save(update_fields=['status'])
    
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
    
    print(f"✅ Заказ #{order.pk} оплачен на сумму {out_sum} ₽")
    
    return HttpResponse(f'OK{inv_id}')


@require_GET
def payment_success(request):
    """
    SuccessURL — сюда попадает клиент после успешной оплаты.
    ИСПРАВЛЕНО: теперь учитываем все Shp_ параметры при проверке подписи.
    """
    inv_id = request.GET.get('InvId', '')
    out_sum = request.GET.get('OutSum', '')
    signature = request.GET.get('SignatureValue', '')
    
    # 🔥 Собираем все Shp_ параметры
    shp_params = {}
    for key, value in request.GET.items():
        if key.startswith('Shp_'):
            shp_params[key] = value
    
    context = {
        'inv_id': inv_id,
        'out_sum': out_sum,
        'order': None,
        'is_valid': False,
    }
    
    if inv_id and signature:
        # 🔥 Передаём shp_params в generate_signature
        expected_signature = generate_signature(
            out_sum, inv_id, settings.ROBOKASSA_PASSWORD1, 
            is_out=False, shp=shp_params
        )
        
        if expected_signature.upper() == signature.upper():
            context['is_valid'] = True
            shp_order_id = shp_params.get('Shp_order_id', inv_id)
            try:
                order = Order.objects.get(pk=shp_order_id)
                if request.user.is_authenticated and order.user != request.user and not request.user.is_staff:
                    order = None
                context['order'] = order
            except Order.DoesNotExist:
                pass
        else:
            print(f"⚠️ Неверная подпись на SuccessURL для заказа {inv_id}")
    
    return render(request, 'payment/success.html', context)


@require_GET
def payment_fail(request):
    """FailURL — сюда попадает клиент, если оплата не прошла."""
    inv_id = request.GET.get('InvId', '')
    order = None
    if inv_id:
        try:
            order = Order.objects.get(pk=inv_id)
            if request.user.is_authenticated and order.user != request.user and not request.user.is_staff:
                order = None
        except Order.DoesNotExist:
            pass
    
    return render(request, 'payment/fail.html', {'order': order})


@require_GET
def debug_signature(request):
    """Временный endpoint для проверки подписи. УДАЛИТЬ ПОСЛЕ ТЕСТА!"""
    if not request.user.is_superuser:
        return HttpResponse('Только для админов', status=403)
    
    test_sum = '100.00'
    test_inv = '999'
    
    sig_out = generate_signature(test_sum, test_inv, settings.ROBOKASSA_PASSWORD1, is_out=True)
    sig_in = generate_signature(test_sum, test_inv, settings.ROBOKASSA_PASSWORD2, is_out=False)
    
    return HttpResponse(f"""
    <pre style="font-family: monospace; padding: 20px;">
    Алгоритм: {settings.ROBOKASSA_HASH_ALGO}
    Тестовая сумма: {test_sum}
    Тестовый InvId: {test_inv}
    
    Подпись исходящая (Password1): {sig_out}
    Подпись входящая (Password2):  {sig_in}
    
    Password1: {'✅ настроен' if settings.ROBOKASSA_PASSWORD1 else '❌ НЕ НАСТРОЕН!'}
    Password2: {'✅ настроен' if settings.ROBOKASSA_PASSWORD2 else '❌ НЕ НАСТРОЕН!'}
    Test mode: {'🧪 ВКЛЮЧЁН' if settings.ROBOKASSA_TEST_MODE else '🔥 Боевой режим'}
    </pre>
    """)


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



@require_GET
def clear_cache_temp(request):
    """ВРЕМЕННЫЙ endpoint для очистки кэша. УДАЛИТЬ ПОСЛЕ ИСПОЛЬЗОВАНИЯ!"""
    if not request.user.is_superuser:
        return HttpResponse('Только для админов', status=403)
    from django.core.cache import cache
    cache.clear()
    return HttpResponse('✅ Кэш очищен')