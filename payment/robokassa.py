import hashlib

from django.conf import settings

# Эта строка напечатается при запуске сервера. Если её нет в логах — файл не загрузился!
print("✅✅✅ ФАЙЛ payment/robokassa.py УСПЕШНО ЗАГРУЖЕН! ✅✅✅")


def generate_signature(out_sum, inv_id, password, is_out=True, shp=None):
    """
    Генерирует подпись строго по формуле из docs.robokassa.ru
    """
    # 1. Приводим сумму к формату с двумя знаками после точки
    out_sum_str = f"{float(out_sum):.2f}"
    inv_id_str = str(inv_id)

    # 2. Формируем базовые части строки
    if is_out:
        parts = [settings.ROBOKASSA_LOGIN, out_sum_str, inv_id_str]
    else:
        parts = [out_sum_str, inv_id_str]

    # 3. Добавляем Shp_ параметры (ОБЯЗАТЕЛЬНО в алфавитном порядке по ключу!)
    if shp:
        sorted_shp = sorted(shp.items(), key=lambda item: item[0])
        for key, value in sorted_shp:
            parts.append(f"{key}={value}")

    # 4. Пароль ВСЕГДА в самом конце
    parts.append(password)

    # 5. Собираем строку через двоеточие
    hash_string = ":".join(parts)
    
    # 🔥 ТОЧНАЯ ПЕЧАТЬ В КОНСОЛЬ (Amvera это всегда покажет)
    print(f"🔥🔥🔥 ROBOKASSA HASH STRING: '{hash_string}' 🔥🔥🔥")

    # 6. Считаем хеш
    hash_algo = getattr(settings, 'ROBOKASSA_HASH_ALGO', 'sha256').lower()
    
    if hash_algo == 'sha256':
        return hashlib.sha256(hash_string.encode('utf-8')).hexdigest()
    else:
        return hashlib.md5(hash_string.encode('utf-8')).hexdigest()


def get_payment_url(order, shp_extra=None):
    """Формирует URL для редиректа клиента на оплату."""
    out_sum = f"{float(order.total):.2f}"
    inv_id = str(order.pk)
    description = f"Заказ №{order.pk} в магазине Правый Берег"
    
    # Формируем словарь Shp_ параметров
    shp = {'Shp_order_id': inv_id}
    
    if shp_extra:
        for k, v in shp_extra.items():
            key = k if str(k).startswith('Shp_') else f'Shp_{k}'
            shp[key] = str(v)

    print(f"📤 Формируем URL для заказа {inv_id} на сумму {out_sum}")

    # Генерируем подпись
    signature = generate_signature(out_sum, inv_id, settings.ROBOKASSA_PASSWORD1, is_out=True, shp=shp)
    
    # Формируем параметры для URL
    params = {
        'MerchantLogin': settings.ROBOKASSA_LOGIN,
        'OutSum': out_sum,
        'InvId': inv_id,
        'Description': description,
        'SignatureValue': signature,
        'Encoding': 'utf-8',
        'Culture': 'ru',
    }
    
    if getattr(settings, 'ROBOKASSA_TEST_MODE', False):
        params['IsTest'] = '1'
    
    # Добавляем Shp_ параметры в итоговый словарь
    for k, v in shp.items():
        params[k] = v
        
    from urllib.parse import urlencode
    query = urlencode(params)
    
    final_url = f"{settings.ROBOKASSA_BASE_URL}?{query}"
    print(f"🔗 ИТОГОВЫЙ URL: {final_url}")
    
    return final_url