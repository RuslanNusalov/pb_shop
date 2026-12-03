import logging
from decimal import Decimal

from django.conf import settings
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from orders.apiship_client import ApiShipClient, normalize_phone_for_ozon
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
    # 🚨 ЭТОТ ПРИНТ ДОЛЖЕН БЫТЬ ВИДЕН В ЛОГАХ ВСЕГДА, ЕСЛИ ФУНКЦИЯ ВЫЗВАНА 🚨
    print("🚨🚨🚨 ФУНКЦИЯ robokassa_result ЗАПУЩЕНА 🚨🚨🚨")
    
    try:
        out_sum = request.POST.get('OutSum', '')
        inv_id = request.POST.get('InvId', '')
        signature = request.POST.get('SignatureValue', '')

        # Собираем Shp_ параметры (если вдруг они есть, но мы их не отправляем, так что будет пусто)
        shp_params = {}
        for key, value in request.POST.items():
            if key.startswith('Shp_'):
                shp_params[key] = value
        
        print(f"📥 Получены данные от Robokassa: OutSum={out_sum}, InvId={inv_id}")

        # Проверка подписи
        expected_signature = generate_signature(out_sum, inv_id, settings.ROBOKASSA_PASSWORD2, is_out=False)
        
        if expected_signature.upper() != signature.upper():
            print(f"❌ Неверная подпись. Ожидалось: {expected_signature}, получено: {signature}")
            return HttpResponse('bad sign')
        
        # Поиск заказа
        try:
            order = Order.objects.get(pk=inv_id)
        except (Order.DoesNotExist, ValueError):
            print(f"❌ Заказ #{inv_id} не найден")
            return HttpResponse('order not found')
        
        # Проверка суммы
        if Decimal(out_sum) != order.total:
            print(f"❌ Неверная сумма! Ожидалось: {order.total}, получено: {out_sum}")
            return HttpResponse('bad sum')
        
        # Обновление статуса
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
        
        print(f"✅ Заказ #{order.pk} успешно сохранен как оплаченный")

        # ==========================================
        # ПРОВЕРКА ОТПРАВКИ В APISHIP
        # ==========================================
        d_method = getattr(order, 'delivery_method', '')
        o_point_id = getattr(order, 'ozon_point_id', '')
        
        print(f"🔍 DEBUG CHECK: delivery_method='{d_method}' | ozon_point_id='{o_point_id}'")

        # Проверяем, содержит ли способ доставки слово 'ozon' и что ID пункта выдачи не пустой
        if 'ozon' in str(d_method).lower() and o_point_id and str(o_point_id).strip():
            print("✅ DEBUG: Условие выполнено! Начинаем создание заказа в ApiShip...")
            
            try:
                total_weight = 500
                order_items_for_api = []
                order_items = getattr(order, 'items', getattr(order, 'order_items', None))
                
                if order_items:
                    for item in order_items.all():
                        product = getattr(item, 'product', None)
                        item_weight_kg = float(getattr(product, 'weight', 0.5) or 0.5)
                        item_weight_g = max(int(item_weight_kg * 1000), 1)
                        qty = max(int(getattr(item, 'quantity', 1) or 1), 1)
                        total_weight += item_weight_g * qty
                        
                        articul = str(
                            getattr(item.product_size, 'ozon_sku', '') or
                            getattr(product, 'ozon_offer_id', '') or 
                            str(getattr(product, 'id', ''))
                        )

                        # 🔥 Оценочная стоимость за единицу (число, не строка!)
                        item_price = float(getattr(item, 'price', 0) or 0)
                        item_assessed_cost = max(item_price, 1.0)  # Минимум 1 рубль

                        order_items_for_api.append({
                            "articul": articul[:100],
                            "description": str(getattr(product, 'name', 'Товар'))[:100],
                            "quantity": qty,
                            "weight": item_weight_g,
                            "assessedCost": item_assessed_cost
                        })

                # Безопасное преобразование ID в int
                try:
                    point_id_int = int(o_point_id)
                except (ValueError, TypeError):
                    print(f"⚠️ Неверный формат ozon_point_id: {o_point_id}")
                    point_id_int = 0

                                # 🔥 Считаем общую оценочную стоимость как СУММУ по товарам
                # Это критически важно: сумма item.assessedCost * quantity должна равняться cost.assessedCost
                total_assessed_cost = sum(
                    item_data["assessedCost"] * item_data["quantity"] 
                    for item_data in order_items_for_api
                )
                # Гарантируем минимум 1 рубль
                total_assessed_cost = max(total_assessed_cost, 1.0)

                if point_id_int > 0:
                    # 1. Рассчитываем общую оценочную стоимость
                    total_items_assessed_cost = sum(
                        item_data["assessedCost"] * item_data["quantity"] 
                        for item_data in order_items_for_api
                    )
                    total_items_assessed_cost = max(float(total_items_assessed_cost), 1.0)

                    # 🔥 Форматируем как СТРОКУ с двумя знаками после точки (требование валидатора ApiShip/Ozon)
                    assessed_cost_str = f"{total_items_assessed_cost:.2f}"

                    apiship_payload = {
                        "order": {
                            "clientNumber": str(order.pk),
                            "providerKey": "ozonlog",
                            "pickupType": 2,
                            "deliveryType": 2,
                            "tariffId": int(getattr(order, 'ozon_tariff_id', 1) or 1),
                            "weight": int(total_weight),
                            "pointOutId": int(point_id_int)
                        },
                        "cost": {
                            # 🔥 СТРОКА "900.00", а не число 900 или 900.0
                            "assessedCost": assessed_cost_str,
                            "codCost": "0.00",
                            "deliveryCost": "0.00",
                            "paymentMethod": 4  # 4 = Безналичная оплата (так как уже оплачено через Robokassa)
                        },
                        "sender": {
                            "contactName": "Правый Берег",
                            "phone": "+79626940047",
                            "countryCode": "RU",
                            "region": "Санкт-Петербург",
                            "city": "Санкт-Петербург",
                            "street": "Кузнецовская улица",
                            "house": "58",
                            "block": "1",
                            "addressString": "Россия, Санкт-Петербург, Кузнецовская улица, 58, корпус 1"
                        },
                        "recipient": {
                            "contactName": str(getattr(order, 'first_name', 'Получатель') + ' ' + getattr(order, 'last_name', '')).strip()[:100],
                            "phone": normalize_phone_for_ozon(getattr(order, 'phone', '')),
                            "email": str(getattr(order, 'email', '')).strip(),
                            "countryCode": "RU",
                            "region": str(getattr(order, 'region', 'Не указан')).strip(),
                            "city": str(getattr(order, 'city', 'Не указан')).strip(),
                            "addressString": str(getattr(order, 'address', 'ПВЗ Ozon')).strip()
                        },
                        "places": [{
                            "placeNumber": str(order.pk),
                            "weight": int(total_weight),
                            "items": order_items_for_api
                        }]
                    }
                    
                    # 🔥 Также форматируем assessedCost внутри items как строку "900.00"
                    for item in apiship_payload["places"][0]["items"]:
                        item["assessedCost"] = f"{float(item['assessedCost']):.2f}"
                        item["weight"] = int(item["weight"])
                        item["quantity"] = int(item["quantity"])
                    
                    import json
                    print("🔥🔥🔥 PAYLOAD ДЛЯ APISHIP:")
                    print(json.dumps(apiship_payload, indent=2, ensure_ascii=False))
                    print("🔥🔥🔥 КОНЕЦ PAYLOAD 🔥🔥🔥")
                    
                    print(f"📤 DEBUG: Отправляем запрос в ApiShip...")
                    apiship_client = ApiShipClient()
                    apiship_result = apiship_client.create_order(apiship_payload)
                    
                    if apiship_result.get("success"):
                        order.apiship_order_id = str(apiship_result["data"]["orderId"])
                        order.save(update_fields=['apiship_order_id'])
                        print(f"✅ УСПЕХ: Заказ #{order.pk} передан в ApiShip, ID: {order.apiship_order_id}")
                    else:
                        print(f"❌ ОШИБКА APISHIP: {apiship_result.get('error')} | Детали: {apiship_result.get('details')}")
                    
            except Exception as e:
                import traceback
                print(f"💥 КРИТИЧЕСКАЯ ОШИБКА внутри блока ApiShip: {e}")
                print(traceback.format_exc())
        else:
            print(f"⚠️ DEBUG: Условие НЕ выполнено. Пропускаем ApiShip.")

        # 🔥 КРИТИЧЕСКИ ВАЖНО: Сообщаем Robokassa, что всё прошло успешно!
        return HttpResponse(f'OK{inv_id}')

    except Exception as e:
        import traceback
        print(f"💥💥💥 ГЛОБАЛЬНАЯ ОШИБКА В robokassa_result: {e}")
        print(traceback.format_exc())
        return HttpResponse('internal error', status=500)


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
