import json
from decimal import Decimal


def build_receipt(order):
    """
    Формирует JSON Receipt для Robokassa по требованиям 54-ФЗ.
    
    Структура:
    - Товары из заказа (payment_object: commodity)
    - Доставка отдельной строкой (payment_object: service), если есть
    """
    from django.conf import settings
    
    if not getattr(settings, 'ROBOKASSA_RECEIPT_ENABLED', True):
        return None
    
    sno = getattr(settings, 'ROBOKASSA_RECEIPT_SNO', 'osn')
    default_tax = getattr(settings, 'ROBOKASSA_RECEIPT_TAX', 'none')
    
    items = []
    
    # 1. Товары заказа
    order_items = order.items.select_related('product', 'product_size__size').all()
    for item in order_items:
        product = item.product
        product_size = item.product_size
        size_name = getattr(product_size.size, 'name', '') if product_size and product_size.size else ''
        
        # Формируем название: "Худи Живи сияй побеждай, размер S"
        name = f"{product.name}, размер {size_name}".strip() if size_name else product.name
        name = name[:128]  # Robokassa ограничивает 128 символами
        
        # Сумма позиции = цена * количество (уже посчитана в OrderItem.price)
        item_sum = float(item.price * item.quantity)
        
        # Проверяем маркировку (Честный знак) — для одежды обязательна!
        nomenclature_code = None
        if hasattr(product, 'nomenclature_code') and product.nomenclature_code:
            nomenclature_code = product.nomenclature_code
        elif hasattr(product_size, 'nomenclature_code') and product_size.nomenclature_code:
            nomenclature_code = product_size.nomenclature_code
        
        item_data = {
            "name": name,
            "quantity": int(item.quantity),
            "sum": round(item_sum, 2),
            "payment_method": "full_payment",
            "payment_object": "commodity",
            "tax": default_tax,
        }
        
        if nomenclature_code:
            item_data["nomenclature_code"] = nomenclature_code
        
        items.append(item_data)
    
    # 2. Доставка — отдельной строкой (если есть)
    delivery_cost = float(order.delivery_cost or 0)
    if delivery_cost > 0:
        delivery_name = "Доставка"
        if order.delivery_method == 'ozon':
            delivery_name = "Доставка Ozon (ПВЗ)"
        elif order.delivery_method == 'cdek':
            delivery_name = "Доставка СДЭК (ПВЗ)"
        elif order.delivery_method == 'pickup':
            delivery_name = None  # Самовывоз бесплатный — не добавляем
        
        if delivery_name:
            items.append({
                "name": delivery_name,
                "quantity": 1,
                "sum": round(delivery_cost, 2),
                "payment_method": "full_payment",
                "payment_object": "service",
                "tax": default_tax,
            })
    
    # 3. Промокод — скидка отдельной строкой с отрицательной суммой
    if order.promo_discount and float(order.promo_discount) > 0:
        promo_name = f"Скидка по промокоду {order.promo_code.code}" if order.promo_code else "Скидка"
        items.append({
            "name": promo_name[:128],
            "quantity": 1,
            "sum": -round(float(order.promo_discount), 2),
            "payment_method": "full_payment",
            "payment_object": "service",
            "tax": default_tax,
        })
    
    # 4. Проверка: сумма позиций должна равняться total заказа
    items_total = sum(item["sum"] for item in items)
    order_total = float(order.total)
    
    if abs(items_total - order_total) > 0.01:
        # Корректировка: добавляем/убираем копейки в последнюю позицию
        diff = round(order_total - items_total, 2)
        if items:
            items[-1]["sum"] = round(items[-1]["sum"] + diff, 2)
    
    receipt = {
        "sno": sno,
        "items": items,
    }
    
    return receipt


def receipt_to_url_param(receipt):
    """
    Преобразует Receipt в URL-кодированную строку для Robokassa.
    """
    if not receipt:
        return None
    
    json_str = json.dumps(receipt, ensure_ascii=False, separators=(',', ':'))
    from urllib.parse import quote
    return quote(json_str, safe='')