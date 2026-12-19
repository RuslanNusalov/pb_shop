import json
import logging
from decimal import Decimal
from urllib.parse import quote

logger = logging.getLogger(__name__)


def build_receipt(order):
    """
    Формирует Receipt как dict для Robokassa по требованиям 54-ФЗ.
    """
    from django.conf import settings

    if not getattr(settings, 'ROBOKASSA_RECEIPT_ENABLED', True):
        return None

    sno = getattr(settings, 'ROBOKASSA_RECEIPT_SNO', 'usn_income')
    default_tax = getattr(settings, 'ROBOKASSA_RECEIPT_TAX', 'none')

    items = []

    # 1. Товары заказа
    order_items = order.items.select_related('product', 'product_size__size').all()
    for item in order_items:
        product = item.product
        product_size = item.product_size
        size_name = (
            getattr(product_size.size, 'name', '')
            if product_size and product_size.size else ''
        )

        name = f"{product.name}, размер {size_name}".strip() if size_name else product.name
        name = name[:128]

        item_sum = float(item.price * item.quantity)

        # Маркировка (Честный знак)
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

    # 2. Доставка — отдельной строкой
    delivery_cost = float(order.delivery_cost or 0)
    if delivery_cost > 0:
        delivery_name = "Доставка"
        if order.delivery_method == 'ozon':
            delivery_name = "Доставка Ozon (ПВЗ)"
        elif order.delivery_method == 'cdek':
            delivery_name = "Доставка СДЭК (ПВЗ)"

        items.append({
            "name": delivery_name,
            "quantity": 1,
            "sum": round(delivery_cost, 2),
            "payment_method": "full_payment",
            "payment_object": "service",
            "tax": default_tax,
        })

    # 3. Промокод — скидка с отрицательной суммой
    if order.promo_discount and float(order.promo_discount) > 0:
        promo_name = (
            f"Скидка по промокоду {order.promo_code.code}"
            if order.promo_code else "Скидка"
        )
        items.append({
            "name": promo_name[:128],
            "quantity": 1,
            "sum": -round(float(order.promo_discount), 2),
            "payment_method": "full_payment",
            "payment_object": "service",
            "tax": default_tax,
        })

    # 4. Проверка суммы позиций = total заказа
    items_total = round(sum(item["sum"] for item in items), 2)
    order_total = round(float(order.total), 2)
    logger.info(f"🧾 Receipt сумма: items={items_total}, order.total={order_total}, diff={items_total - order_total}")

    if abs(items_total - order_total) > 0.01 and items:
        diff = round(order_total - items_total, 2)
        items[-1]["sum"] = round(items[-1]["sum"] + diff, 2)

    return {
        "sno": sno,
        "items": items,
    }


def receipt_raw_json(receipt):
    """
    Сырой JSON — кладём в скрытое поле формы.
    Браузер сам закодирует его при POST.
    """
    return json.dumps(receipt, ensure_ascii=False, separators=(',', ':'))


def receipt_for_signature(receipt):
    """
    URL-кодированный JSON для подписи.
    Важно: quote_plus кодирует пробел как '+', а quote — как '%20'.
    Robokassa при SHA256 ожидает %20 (обычный quote), но с полным
    набором зарезервированных символов.
    """
    raw = receipt_raw_json(receipt)
    # Полное кодирование: не оставляем никаких safe-символов
    return quote(raw, safe='')

def receipt_to_url_param(receipt):
    """Старое название — теперь алиас на receipt_for_signature."""
    return receipt_for_signature(receipt) if receipt else None