import json
import logging

from django.conf import settings

from main.dimensions_config import (
    CATEGORY_DIMENSIONS,
    CLOTHING_COMPRESSION_RATIO,
    DEFAULT_DIMENSIONS,
    MIN_PACKAGE_HEIGHT_CM,
    PACKAGING_WEIGHT_GRAMS,
)

from .apiship_client import ApiShipClient, normalize_phone_for_ozon

logger = logging.getLogger(__name__)


def send_order_to_apiship(order):
    """
    Отправляет заказ в ApiShip (Ozon) после успешной оплаты.
    """
    d_method = getattr(order, 'delivery_method', '')
    o_point_id = getattr(order, 'ozon_point_id', '')
    
    if 'ozon' not in str(d_method).lower() or not o_point_id:
        logger.info(f"ℹ️ Заказ #{order.pk} не является Ozon-доставкой, пропускаем")
        return {'success': False, 'error': 'Не Ozon-доставка', 'apiship_order_id': None}
    
    try:
        # 1. Собираем данные товаров
        order_items_for_api = []
        order_items = getattr(order, 'items', getattr(order, 'order_items', None))
        
        if not order_items:
            logger.warning(f"⚠️ Заказ #{order.pk} не содержит товаров")
            return {'success': False, 'error': 'Нет товаров в заказе', 'apiship_order_id': None}
        
        items_qs = order_items.all().select_related(
            'product', 'product__category', 'product_size', 'product_size__size'
        )
        
        for item in items_qs:
            product = item.product
            qty = max(int(getattr(item, 'quantity', 1) or 1), 1)
            item_price = float(getattr(item, 'price', 0) or 0)
            
            category = getattr(product, 'category', None)
            category_slug = getattr(category, 'slug', '') if category else ''
            dims = CATEGORY_DIMENSIONS.get(category_slug, DEFAULT_DIMENSIONS)
            item_weight_g = max(int(dims['weight_kg'] * 1000), 1)
            
            articul = getattr(item.product_size, 'ozon_sku', '') or ''
            
            if not articul:
                size_name = getattr(getattr(item.product_size, 'size', None), 'name', 'Неизвестный')
                error_msg = f"У товара '{product.name}' (размер: {size_name}) не заполнен Ozon SKU"
                logger.error(f"❌ {error_msg}")
                return {'success': False, 'error': error_msg, 'apiship_order_id': None}
            
            order_items_for_api.append({
                "articul": str(articul)[:100],
                "description": str(getattr(product, 'name', 'Товар'))[:100],
                "quantity": qty,
                "weight": item_weight_g,
                "length": int(dims['length_cm']),
                "width": int(dims['width_cm']),
                "height": int(dims['height_cm']),
                "assessedCost": max(item_price, 1.0),
            })
        
        if not order_items_for_api:
            logger.error(f"❌ Заказ #{order.pk}: не удалось собрать данные ни одного товара")
            return {'success': False, 'error': 'Ошибка сбора данных товаров', 'apiship_order_id': None}

        # 2. Умная сборка упаковки
        box_length = max(item['length'] for item in order_items_for_api)
        box_width = max(item['width'] for item in order_items_for_api)
        raw_height_sum = sum(item['height'] * item['quantity'] for item in order_items_for_api)
        box_height = max(int(raw_height_sum * CLOTHING_COMPRESSION_RATIO), MIN_PACKAGE_HEIGHT_CM)
        items_total_weight = sum(item['weight'] * item['quantity'] for item in order_items_for_api)
        box_weight = items_total_weight + PACKAGING_WEIGHT_GRAMS
        
        # 3. Общая оценочная стоимость
        total_assessed_cost = sum(item_data["assessedCost"] * item_data["quantity"] for item_data in order_items_for_api)
        total_assessed_cost = max(float(total_assessed_cost), 1.0)
        assessed_cost_str = f"{total_assessed_cost:.2f}"
        
        # 4. Преобразуем ID пункта выдачи
        try:
            point_id_int = int(o_point_id)
        except (ValueError, TypeError):
            logger.error(f"❌ Неверный формат ozon_point_id: {o_point_id}")
            return {'success': False, 'error': 'Неверный ID пункта выдачи', 'apiship_order_id': None}
        
        if point_id_int <= 0:
            logger.error(f"❌ ozon_point_id <= 0: {point_id_int}")
            return {'success': False, 'error': 'Неверный ID пункта выдачи', 'apiship_order_id': None}
        
        # 5. Получаем тарифы
        apiship_client = ApiShipClient()
        receiver_city = getattr(order, 'city', 'Санкт-Петербург') or 'Санкт-Петербург'
        
        available_tariffs = apiship_client.get_available_tariffs(
            point_out_id=point_id_int,
            weight=box_weight,
            length=box_length,
            width=box_width,
            height=box_height,
            receiver_city=receiver_city,
            provider_key="ozonlog"  # 🔥 Явно указываем провайдер
        )
        
        if not available_tariffs:
            error_msg = f"Нет доступных тарифов для ПВЗ {point_id_int}"
            logger.error(f"❌ {error_msg}")
            return {'success': False, 'error': error_msg, 'apiship_order_id': None}
        
        # 🔥 Сортируем тарифы по стоимости и берём самый дешёвый
        available_tariffs_sorted = sorted(
            available_tariffs, 
            key=lambda t: float(t.get('deliveryCost') or float('inf'))
        )
        
        # Логируем все найденные тарифы
        logger.info(f"📋 Доступные тарифы Ozon для ПВЗ {point_id_int}:")
        for i, t in enumerate(available_tariffs_sorted):
            logger.info(f"   {i+1}. ID={t.get('tariffId')}, {t.get('tariffName')}: {t.get('deliveryCost')}₽")
        
        selected_tariff = available_tariffs_sorted[0]
        tariff_id = selected_tariff.get('tariffId')
        tariff_name = selected_tariff.get('tariffName', 'Без названия')
        tariff_cost = selected_tariff.get('deliveryCost', 0)
        
        if not tariff_id:
            logger.error(f"❌ Не удалось определить tariffId: {selected_tariff}")
            return {'success': False, 'error': 'Ошибка структуры тарифа', 'apiship_order_id': None}
            
        logger.info(f"💰 Ozon: выбран тариф ID={tariff_id}, '{tariff_name}', стоимость={tariff_cost}₽, ПВЗ={point_id_int}")

        # 6. Формируем payload
        apiship_payload = {
            "order": {
                "clientNumber": str(order.pk),
                "providerKey": "ozonlog",
                "pickupType": 1,
                "deliveryType": 2,
                "tariffId": int(tariff_id),
                "weight": int(box_weight),
                "pointOutId": point_id_int,
                "schemaCode": "MIX",
                "warehouseId": getattr(settings, 'OZON_WAREHOUSE_ID', 1020005036570360)
            },
            "cost": {
                "assessedCost": assessed_cost_str,
                "codCost": "0.00",
                "deliveryCost": "0.00",
                "paymentMethod": 4,
                "isDeliveryPayedByRecipient": 0
            },
            "sender": {
                "contactName": "Правый Берег",
                "phone": "+79626940047",
                "countryCode": "RU",
                "region": "Санкт-Петербург",
                "city": "Санкт-Петербург",
                "street": "ШЛИССЕЛЬБУРГСКИЙ ПРОСПЕКТ",
                "house": "12",
                "addressString": "Россия, Санкт-Петербург, ШЛИССЕЛЬБУРГСКИЙ ПРОСПЕКТ, 12"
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
                "weight": int(box_weight),
                "length": int(box_length),
                "width": int(box_width),
                "height": int(box_height),
                "items": order_items_for_api
            }]
        }
        
        print(
            f"📦 Заказ #{order.pk} → ApiShip (Ozon) | "
            f"Товаров: {len(order_items_for_api)} | "
            f"Упаковка: {box_length}×{box_width}×{box_height}см | "
            f"Вес: {box_weight}г | "
            f"Тариф: {tariff_id} ({tariff_name}) | "
            f"ПВЗ: {point_id_int} | "
            f"Сумма: {assessed_cost_str}₽"
        )
        
        # 7. Отправляем в ApiShip
        apiship_result = apiship_client.create_order(apiship_payload)

         # 🔥 КРИТИЧНОЕ ЛОГИРОВАНИЕ: смотрим ВСЁ, что вернул ApiShip
        import json
        print(f"🔥🔥🔥 ПОЛНЫЙ ОТВЕТ ApiShip.create_order():")
        print(json.dumps(apiship_result, ensure_ascii=False, indent=2)[:3000])
        print(f"🔥 Тип apiship_result: {type(apiship_result)}")
        print(f"🔥 Ключи верхнего уровня: {list(apiship_result.keys()) if isinstance(apiship_result, dict) else 'не dict'}")
        if isinstance(apiship_result, dict) and 'data' in apiship_result:
            data = apiship_result['data']
            print(f"🔥 Тип data: {type(data)}")
            print(f"🔥 Ключи data: {list(data.keys()) if isinstance(data, dict) else 'не dict'}")
        
        if apiship_result.get("success"):
            apiship_order_id = str(apiship_result["data"]["orderId"])
            order.apiship_order_id = apiship_order_id
            order.ozon_tariff_id = tariff_id
            
            # 🔥 ЗАПРАШИВАЕМ ДЕТАЛИ ЗАКАЗА У APISHIP (там есть splits и delivery_schema)
            print(f"🔍 Запрашиваем детали заказа #{apiship_order_id} у ApiShip...")
                        # 🔥 ЗАПРАШИВАЕМ ДЕТАЛИ ЗАКАЗА У APISHIP
            logger.info(f"🔍 Запрашиваем детали заказа #{apiship_order_id} у ApiShip...")
            details_result = apiship_client.get_order_details(apiship_order_id)
            
            delivery_schema = None
            if details_result.get('success'):
                details_data = details_result.get('data', {})
                
                # 🔥 ДЕТАЛЬНОЕ ЛОГИРОВАНИЕ ПОДОЗРИТЕЛЬНЫХ ПОЛЕЙ
                import json
                for key in ['extendedInfo', 'extraParams', 'plannedDeliveryDates', 'order']:
                    value = details_data.get(key)
                    if value is not None:
                        logger.info(f"🔍 {key}: тип={type(value).__name__}, значение={json.dumps(value, ensure_ascii=False)[:500] if isinstance(value, (dict, list)) else str(value)[:200]}")
                
                delivery_schema = extract_delivery_schema(details_data)
            else:
                logger.warning(f"⚠️ Не удалось получить детали заказа: {details_result.get('error')}")
            
            # 🔥 FALLBACK: если схема не определилась — предполагаем FBS
            if not delivery_schema:
                delivery_schema = 'FBS'
                logger.warning(f"⚠️ Схема не определилась для заказа #{order.pk}, используем FBS по умолчанию")
            
            order.delivery_schema = delivery_schema
            print(f"🎯 Итоговая схема для заказа #{order.pk}: {delivery_schema}")
            
            order.save(update_fields=['apiship_order_id', 'ozon_tariff_id', 'delivery_schema'])
            
            # 🔥 ЛОГИРУЕМ ДЕЙСТВИЯ В ЗАВИСИМОСТИ ОТ СХЕМЫ
            if delivery_schema == 'FBO':
                logger.info(f"✅ Заказ #{order.pk}: FBO — Ozon доставит сам со своего склада. Везти в пункт приёма НЕ нужно.")
            elif delivery_schema == 'FBS':
                logger.info(f"✅ Заказ #{order.pk}: FBS — Нужно везти товар в пункт приёма Ozon.")
            
            return {
                'success': True, 
                'apiship_order_id': apiship_order_id, 
                'error': None,
                'delivery_schema': delivery_schema
            }
        else:
            error_msg = apiship_result.get('error')
            error_details = apiship_result.get('details')
            
            # 🔥 Специальная обработка ошибки "Не удалось получить подходящее предложение по тарифу"
            if error_msg and 'тариф' in str(error_msg).lower():
                logger.warning(
                    f"⚠️ ApiShip не смог создать FBS-заказ для #{order.pk}.\n"
                    f"   Возможно, товар на складе Ozon (FBO).\n"
                    f"   Попробуйте пересоздать заказ с warehouseId из Ozon Seller API."
                )
            
            logger.error(
                f"❌ ApiShip ошибка для заказа #{order.pk}:\n"
                f"  ПВЗ: {point_id_int}\n"
                f"  Тариф: {tariff_id}\n"
                f"  Вес: {box_weight}г\n"
                f"  Габариты: {box_length}×{box_width}×{box_height}см\n"
                f"  Товары: {[item['articul'] for item in order_items_for_api]}\n"
                f"  Ошибка: {error_msg}\n"
                f"  Детали: {error_details}"
            )
            return {'success': False, 'apiship_order_id': None, 'error': f"{error_msg}: {error_details}"}
            
    except Exception as e:
        logger.exception(f"💥 Критическая ошибка при отправке заказа #{order.pk} в ApiShip: {e}")  # 🔥 logger вместо print
        return {'success': False, 'apiship_order_id': None, 'error': str(e)}


def send_order_to_cdek(order):
    """
    Отправляет заказ в СДЭК через ApiShip после успешной оплаты.
    """
    cdek_point_id = getattr(order, 'cdek_point_id', '')
    
    if not cdek_point_id:
        logger.info(f"ℹ️ Заказ #{order.pk} не является СДЭК-доставкой")
        return {'success': False, 'error': 'Не указан ПВЗ СДЭК', 'apiship_order_id': None}
    
    try:
        # 1. Собираем данные товаров
        order_items_for_api = []
        order_items = getattr(order, 'items', getattr(order, 'order_items', None))
        
        if not order_items:
            return {'success': False, 'error': 'Нет товаров в заказе', 'apiship_order_id': None}
        
        items_qs = order_items.all().select_related('product', 'product__category')
        
        for item in items_qs:
            product = item.product
            qty = max(int(getattr(item, 'quantity', 1) or 1), 1)
            item_price = float(getattr(item, 'price', 0) or 0)
            
            articul = str(getattr(product, 'sku', '') or getattr(product, 'article', '') or product.id)[:100]
            
            category = getattr(product, 'category', None)
            category_slug = getattr(category, 'slug', '') if category else ''
            dims = CATEGORY_DIMENSIONS.get(category_slug, DEFAULT_DIMENSIONS)
            item_weight_g = max(int(dims['weight_kg'] * 1000), 1)
            
            order_items_for_api.append({
                "articul": articul,
                "description": str(getattr(product, 'name', 'Товар'))[:100],
                "quantity": qty,
                "weight": item_weight_g,
                "length": int(dims['length_cm']),
                "width": int(dims['width_cm']),
                "height": int(dims['height_cm']),
                "assessedCost": max(item_price, 1.0),
            })
        
        if not order_items_for_api:
            return {'success': False, 'error': 'Ошибка сбора товаров', 'apiship_order_id': None}
        
        # 2. Расчёт упаковки (та же логика, что и для Ozon)
        box_length = max(item['length'] for item in order_items_for_api)
        box_width = max(item['width'] for item in order_items_for_api)
        raw_height_sum = sum(item['height'] * item['quantity'] for item in order_items_for_api)
        box_height = max(int(raw_height_sum * CLOTHING_COMPRESSION_RATIO), MIN_PACKAGE_HEIGHT_CM)
        items_total_weight = sum(item['weight'] * item['quantity'] for item in order_items_for_api)
        box_weight = items_total_weight + PACKAGING_WEIGHT_GRAMS
        
        total_assessed_cost = max(float(sum(item["assessedCost"] * item["quantity"] for item in order_items_for_api)), 1.0)
        assessed_cost_str = f"{total_assessed_cost:.2f}"
        
        point_id_int = int(cdek_point_id)
        
        # 3. Динамический подбор тарифа СДЭК
        apiship_client = ApiShipClient()
        receiver_city = getattr(order, 'city', 'Санкт-Петербург') or 'Санкт-Петербург'
        
        available_tariffs = apiship_client.get_available_tariffs(
            point_out_id=point_id_int,
            weight=box_weight,
            length=box_length,
            width=box_width,
            height=box_height,
            receiver_city=receiver_city,
            provider_key="cdek"
        )
        
        if not available_tariffs:
            error_msg = f"Нет доступных тарифов СДЭК для ПВЗ {point_id_int}"
            logger.error(f"❌ {error_msg}")
            return {'success': False, 'error': error_msg, 'apiship_order_id': None}
        
                # 🔥 Сортируем тарифы по стоимости и берём самый дешёвый
        available_tariffs_sorted = sorted(
            available_tariffs, 
            key=lambda t: float(t.get('deliveryCost') or float('inf'))
        )
        
        # Логируем все найденные тарифы для отладки
        logger.info(f"📋 Доступные тарифы СДЭК для ПВЗ {point_id_int}:")
        for i, t in enumerate(available_tariffs_sorted):
            logger.info(f"   {i+1}. ID={t.get('tariffId')}, {t.get('tariffName')}: {t.get('deliveryCost')}₽")
        
        selected_tariff = available_tariffs_sorted[0]
        tariff_id = selected_tariff.get('tariffId')
        tariff_name = selected_tariff.get('tariffName', 'Без названия')
        tariff_cost = selected_tariff.get('deliveryCost', 0)
        
        logger.info(f"💰 СДЭК: выбран тариф ID={tariff_id} ({tariff_name}), стоимость={tariff_cost}₽ для ПВЗ {point_id_int}")
        
        if not tariff_id:
            return {'success': False, 'error': 'Ошибка структуры тарифа СДЭК', 'apiship_order_id': None}
        
        # 4. Формируем payload для СДЭК
        apiship_payload = {
            "order": {
                "clientNumber": str(order.pk),
                "providerKey": "cdek",  # 🔥 Ключ СДЭК
                "pickupType": 2,        # 2 = сдача в пункт приёма СДЭК
                "deliveryType": 2,      # 2 = доставка до ПВЗ СДЭК
                "tariffId": int(tariff_id),
                "weight": int(box_weight),
                "pointOutId": point_id_int
            },
            "cost": {
                "assessedCost": assessed_cost_str,
                "codCost": "0.00",
                "deliveryCost": "0.00",
                "paymentMethod": 4,     # 4 = предоплата
                "isDeliveryPayedByRecipient": 0
            },
            "services": [],
            "sender": {
                "contactName": "Правый Берег",
                "phone": "+79626940047",
                "countryCode": "RU",
                "region": "Санкт-Петербург",
                "city": "Санкт-Петербург",
                "street": "ШЛИССЕЛЬБУРГСКИЙ ПРОСПЕКТ",
                "house": "12",
                "addressString": "Россия, Санкт-Петербург, ШЛИССЕЛЬБУРГСКИЙ ПРОСПЕКТ, 12"
            },
            "recipient": {
                "contactName": str(getattr(order, 'first_name', 'Получатель') + ' ' + getattr(order, 'last_name', '')).strip()[:100],
                "phone": normalize_phone_for_ozon(getattr(order, 'phone', '')),
                "email": str(getattr(order, 'email', '')).strip(),
                "countryCode": "RU",
                "region": str(getattr(order, 'region', 'Не указан')).strip(),
                "city": str(getattr(order, 'city', 'Не указан')).strip(),
                "addressString": str(getattr(order, 'address', 'ПВЗ СДЭК')).strip()
            },
            "places": [{
                "placeNumber": str(order.pk),
                "weight": int(box_weight),
                "length": int(box_length),
                "width": int(box_width),
                "height": int(box_height),
                "items": order_items_for_api
            }]
        }
        
        logger.info(f"📦 СДЭК: Заказ #{order.pk} → ПВЗ {point_id_int} | Вес: {box_weight}г | Тариф: {tariff_id}")
        
        # 5. Отправляем в ApiShip
        apiship_result = apiship_client.create_order(apiship_payload)
        
        if apiship_result.get("success"):
            apiship_order_id = str(apiship_result["data"]["orderId"])
            order.apiship_order_id = apiship_order_id
            order.cdek_tariff_id = tariff_id
            order.save(update_fields=['apiship_order_id', 'cdek_tariff_id'])
            logger.info(f"✅ Заказ #{order.pk} передан в СДЭК, ID: {apiship_order_id}")
            return {'success': True, 'apiship_order_id': apiship_order_id, 'error': None}
        else:
            error_msg = apiship_result.get('error')
            error_details = apiship_result.get('details')
            logger.error(f"❌ СДЭК ошибка для заказа #{order.pk}: {error_msg} | {error_details}")
            return {'success': False, 'apiship_order_id': None, 'error': f"{error_msg}: {error_details}"}
            
    except Exception as e:
        logger.exception(f"💥 Критическая ошибка СДЭК для заказа #{order.pk}: {e}")
        return {'success': False, 'apiship_order_id': None, 'error': str(e)}

def send_order_to_delivery(order):
    """
    Универсальный диспетчер: определяет провайдера и схему.
    Для Ozon всегда отправляем через ApiShip — Ozon сам выберет FBO/FBS.
    """
    provider = getattr(order, 'delivery_provider', None)
    
    if not provider:
        if getattr(order, 'ozon_point_id', None):
            provider = 'ozon'
        elif getattr(order, 'cdek_point_id', None):
            provider = 'cdek'
        else:
            logger.info(f"ℹ️ Заказ #{order.pk}: служба доставки не определена")
            return {'success': True, 'apiship_order_id': None, 'error': None, 'skipped': True}
    
    print(f"🚚 Заказ #{order.pk}: провайдер '{provider}'")
    
    # 🔥 Для Ozon ВСЕГДА отправляем через ApiShip — Ozon сам решит FBO/FBS
    if provider == 'ozon':
        return send_order_to_apiship(order)
    elif provider == 'cdek':
        return send_order_to_cdek(order)
    elif provider == 'pickup':
        print(f"ℹ️ Заказ #{order.pk}: самовывоз")
        return {'success': True, 'apiship_order_id': None, 'error': None, 'skipped': True}
    else:
        print(f"❌ Неизвестный провайдер: {provider}")
        return {'success': False, 'error': f'Неизвестный провайдер: {provider}', 'apiship_order_id': None}


def calculate_cdek_tariffs(cart, point_out_id, receiver_city="Санкт-Петербург"):
    """
    Рассчитывает тарифы СДЭК на основе реальных габаритов корзины.
    
    Args:
        cart: объект Cart с товарами
        point_out_id: ID ПВЗ СДЭК
        receiver_city: город получателя
    
    Returns:
        dict: {'success': bool, 'tariffs': list, 'box_info': dict, 'error': str|None}
    """
    try:
        cart_items = cart.items.select_related('product', 'product__category')
        
        if not cart_items.exists():
            return {'success': False, 'tariffs': [], 'box_info': {}, 'error': 'Корзина пуста'}
        
        # Собираем габариты товаров
        order_items_for_api = []
        for item in cart_items:
            product = item.product
            qty = max(int(getattr(item, 'quantity', 1) or 1), 1)
            
            category = getattr(product, 'category', None)
            category_slug = getattr(category, 'slug', '') if category else ''
            dims = CATEGORY_DIMENSIONS.get(category_slug, DEFAULT_DIMENSIONS)
            item_weight_g = max(int(dims['weight_kg'] * 1000), 1)
            
            order_items_for_api.append({
                "length": int(dims['length_cm']),
                "width": int(dims['width_cm']),
                "height": int(dims['height_cm']),
                "weight": item_weight_g,
                "quantity": qty
            })
        
        # Расчёт упаковки
        box_length = max(item['length'] for item in order_items_for_api)
        box_width = max(item['width'] for item in order_items_for_api)
        raw_height_sum = sum(item['height'] * item['quantity'] for item in order_items_for_api)
        box_height = max(int(raw_height_sum * CLOTHING_COMPRESSION_RATIO), MIN_PACKAGE_HEIGHT_CM)
        items_total_weight = sum(item['weight'] * item['quantity'] for item in order_items_for_api)
        box_weight = items_total_weight + PACKAGING_WEIGHT_GRAMS
        
        # Запрос тарифов
        client = ApiShipClient()
        available_tariffs = client.get_available_tariffs(
            point_out_id=point_out_id,
            weight=box_weight,
            length=box_length,
            width=box_width,
            height=box_height,
            receiver_city=receiver_city,
            provider_key="cdek"
        )
        
        if not available_tariffs:
            return {
                'success': False, 
                'tariffs': [], 
                'box_info': {}, 
                'error': 'Нет доступных тарифов СДЭК для этого ПВЗ'
            }
        
        # Сортировка по цене
        tariffs_sorted = sorted(
            available_tariffs, 
            key=lambda t: float(t.get('deliveryCost') or float('inf'))
        )
        
        box_info = {
            'length': box_length,
            'width': box_width,
            'height': box_height,
            'weight': box_weight,
            'dimensions_str': f"{box_length}×{box_width}×{box_height}см"
        }
        
        logger.info(
            f"✅ СДЭК расчёт: ПВЗ {point_out_id}, "
            f"габариты {box_info['dimensions_str']}, "
            f"вес {box_weight}г, "
            f"найдено тарифов: {len(tariffs_sorted)}"
        )
        
        return {
            'success': True, 
            'tariffs': tariffs_sorted, 
            'box_info': box_info, 
            'error': None
        }
        
    except Exception as e:
        logger.exception(f"💥 Ошибка расчёта тарифов СДЭК: {e}")
        return {'success': False, 'tariffs': [], 'box_info': {}, 'error': str(e)}


def extract_delivery_schema(apiship_result):
    """
    Извлекает схему доставки (FBO/FBS) из ответа ApiShip/Ozon.
    Обрабатывает случай, когда splits приходит как СТРОКА JSON.
    """
    try:
        import json
        logger.info(f"🔍 extract_delivery_schema: тип данных = {type(apiship_result)}")
        
        # Логируем верхний уровень
        if isinstance(apiship_result, dict):
            logger.info(f"🔍 Ключи верхнего уровня: {list(apiship_result.keys())}")
            for key, value in apiship_result.items():
                logger.info(f"🔍   '{key}': тип={type(value).__name__}, значение={str(value)[:150]}")
        
        def _try_parse_json_string(s):
            """Пытается распарсить строку как JSON"""
            if not isinstance(s, str):
                return None
            s = s.strip()
            if not (s.startswith('{') or s.startswith('[')):
                return None
            try:
                return json.loads(s)
            except (json.JSONDecodeError, ValueError):
                return None
        
        def _find_schema(obj, depth=0, max_depth=15):
            """Рекурсивно ищет delivery_schema, парсит строки JSON"""
            if depth > max_depth:
                return None
            
            # Если это строка — пробуем распарсить как JSON
            if isinstance(obj, str):
                parsed = _try_parse_json_string(obj)
                if parsed is not None:
                    logger.info(f"🔍 Парсим строку JSON на глубине {depth}")
                    return _find_schema(parsed, depth + 1, max_depth)
                return None
            
            if isinstance(obj, dict):
                # Проверяем прямые ключи
                for key in ['delivery_schema', 'deliverySchema', 'schemaCode', 'schema_code']:
                    if key in obj:
                        val = obj[key]
                        if isinstance(val, str) and val.upper() in ('FBO', 'FBS'):
                            logger.info(f"✅ Найдена схема '{val.upper()}' на глубине {depth}, ключ='{key}'")
                            return val.upper()
                
                # Рекурсивный поиск по всем значениям
                for k, v in obj.items():
                    result = _find_schema(v, depth + 1, max_depth)
                    if result:
                        return result
            
            elif isinstance(obj, list):
                for i, item in enumerate(obj):
                    result = _find_schema(item, depth + 1, max_depth)
                    if result:
                        return result
            
            return None
        
        # 🔥 Ищем схему
        schema = _find_schema(apiship_result)
        if schema:
            logger.info(f"🎯 Итоговая схема: {schema}")
            return schema
        
        # 🔥 FALLBACK: ищем warehouse_id (его наличие = FBO)
        def _find_warehouse(obj, depth=0):
            if depth > 15:
                return None
            if isinstance(obj, str):
                parsed = _try_parse_json_string(obj)
                if parsed is not None:
                    return _find_warehouse(parsed, depth + 1)
                return None
            if isinstance(obj, dict):
                for key in ['warehouse_id', 'warehouseId']:
                    if key in obj and obj[key]:
                        return obj[key]
                for v in obj.values():
                    result = _find_warehouse(v, depth + 1)
                    if result:
                        return result
            elif isinstance(obj, list):
                for item in obj:
                    result = _find_warehouse(item, depth + 1)
                    if result:
                        return result
            return None
        
        warehouse_id = _find_warehouse(apiship_result)
        if warehouse_id:
            logger.info(f"🔍 Схема не найдена явно, но warehouse_id={warehouse_id} → предполагаем FBO")
            return 'FBO'
        
        logger.warning(f"⚠️ Схема не найдена ни явно, ни по warehouse_id")
        return None
        
    except Exception as e:
        logger.exception(f"💥 Ошибка извлечения схемы: {e}")
        return None
