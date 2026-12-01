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
    out_sum = request.POST.get('OutSum', '')
    inv_id = request.POST.get('InvId', '')
    signature = request.POST.get('SignatureValue', '')
    
    # Собираем Shp_ параметры (если вдруг они есть, но мы их не отправляем, так что будет пусто)
    shp_params = {}
    for key, value in request.POST.items():
        if key.startswith('Shp_'):
            shp_params[key] = value
            

    # Проверяем подпись (shp_params будет пустым, хеш сойдется идеально)
    expected_signature = generate_signature(
        out_sum, inv_id, settings.ROBOKASSA_PASSWORD2, 
        is_out=False, shp=shp_params
    )
    
    if expected_signature.upper() != signature.upper():
        logger.error("❌ Неверная подпись ROBOKASSA!")
        return HttpResponse('bad sign')
    
    # 🔥 ИЩЕМ ЗАКАЗ ПО InvId (так как мы передали туда order.pk)
    try:
        order = Order.objects.get(pk=inv_id)
    except (Order.DoesNotExist, ValueError):
        logger.error(f"❌ Заказ #{inv_id} не найден")
        return HttpResponse('order not found')
    
    # Проверяем сумму
    if Decimal(out_sum) != order.total:
        logger.error(f"❌ Неверная сумма! Ожидалось: {order.total}, получено: {out_sum}")
        return HttpResponse('bad sum')
    
    # Обновляем статус заказа и платежа
    order.status = 'paid'
    order.save(update_fields=['status'])
    
    
    # ==========================================
    # АВТОМАТИЧЕСКАЯ ОТПРАВКА В APISHIP (OZON)
    # ==========================================
    if getattr(order, 'delivery_method', '') == 'ozon' and getattr(order, 'ozon_point_id', None):
        from django.conf import settings

        from orders.apiship_client import ApiShipClient, normalize_phone_for_ozon
        
        total_weight = 0
        order_items_for_api = []
        
        # Получаем товары заказа (проверьте related_name: 'items' или 'order_items')
        order_items = getattr(order, 'items', getattr(order, 'order_items', None))
        
        if order_items:
            for item in order_items.all():
                product = getattr(item, 'product', None)
                
                # Вес в граммах (минимум 1г)
                item_weight_kg = float(getattr(product, 'weight', 0.5) or 0.5)
                item_weight_g = max(int(item_weight_kg * 1000), 1)
                qty = max(int(getattr(item, 'quantity', 1) or 1), 1)
                
                total_weight += item_weight_g * qty
                
                # ВАЖНО: Артикул ДОЛЖЕН точно совпадать с offer_id/sku в кабинете Ozon Seller!
                articul = str(getattr(product, 'ozon_offer_id', '') or getattr(product, 'sku', '') or str(getattr(product, 'id', '')))
                
                order_items_for_api.append({
                    "articul": articul[:100], # Ограничиваем длину
                    "description": str(getattr(product, 'name', f'Товар'))[:100],
                    "quantity": qty,
                    "weight": item_weight_g,
                    "assessedCost": max(float(getattr(item, 'price', 0) or 0), 1.0) # Минимум 1 рубль
                })
        else:
            total_weight = 500
            order_items_for_api = [{
                "articul": f"ORDER-{order.pk}",
                "description": f"Заказ №{order.pk}", 
                "quantity": 1, 
                "weight": 500, 
                "assessedCost": max(float(order.total), 1.0)
            }]

        if total_weight == 0:
            total_weight = 500

        # 2. Формируем payload строго по требованиям Ozon через ApiShip
        apiship_payload = {
            "order": {
                "clientNumber": str(order.pk),
                "providerKey": "ozonlog",
                "pickupType": 2,           # 2 = самовывоз со склада (или 1, если курьер Ozon забирает)
                "deliveryType": 2,         # 2 = доставка до ПВЗ
                "tariffId": 1,             # Базовый тариф (уточните в ApiShip, если у вас другой)
                "weight": total_weight,
                "pointOutId": int(order.ozon_point_id)
            },
            "cost": {
                # СТРОГО > 0, иначе Ozon отклонит заявку!
                "assessedCost": max(float(order.total), 1.0), 
                "codCost": 0.0             # 0, так как заказ уже оплачен через Robokassa
            },
            "sender": {
                # Ozon подбирает склад автоматически, указываем только общие данные
                "contactName": "Правый Берег", # Без лишних символов!
                "phone": "+79626940047",
                "countryCode": "RU",
                "region": "Санкт-Петербург",
                "city": "Санкт-Петербург",
                "addressString": "Санкт-Петербург" 
            },
            "recipient": {
                # Чистое ФИО без лишних символов
                "contactName": str(getattr(order, 'name', 'Получатель')).strip()[:100],
                "phone": normalize_phone_for_ozon(getattr(order, 'phone', '')),
                # ОБЯЗАТЕЛЬНО для незарегистрированных на Ozon покупателей!
                "email": str(getattr(order, 'email', '')).strip(), 
                "countryCode": "RU",
                "region": str(getattr(order, 'region', 'Не указан')).strip(),
                "city": str(getattr(order, 'city', 'Не указан')).strip(),
                "addressString": str(getattr(order, 'address', 'ПВЗ Ozon')).strip()
            },
            "places": [
                {
                    "placeNumber": str(order.pk),
                    "weight": total_weight,
                    "items": order_items_for_api
                }
            ]
        }
        
        # 3. Отправляем запрос в ApiShip
        apiship_client = ApiShipClient()
        apiship_result = apiship_client.create_order(apiship_payload)
        
        if apiship_result.get("success"):
            order.apiship_order_id = str(apiship_result["data"]["orderId"])
            order.save(update_fields=['apiship_order_id'])
            logger.info(f"✅ Заказ #{order.pk} успешно передан в ApiShip (Ozon), ID: {order.apiship_order_id}")
        else:
            logger.error(f"❌ Не удалось передать заказ #{order.pk} в ApiShip: {apiship_result.get('error')} | Детали: {apiship_result.get('details')}")
    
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
    
    logger.info(f"✅ Заказ #{order.pk} оплачен на сумму {out_sum} ₽")
    
    # Robokassa ожидает ответ "OK<InvId>"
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
            logger.error(f"⚠️ Неверная подпись на SuccessURL для заказа {inv_id}")
    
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
