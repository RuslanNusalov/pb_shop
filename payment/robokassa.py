import hashlib

from django.conf import settings


def generate_signature(out_sum, inv_id, password, is_out=True, shp=None):
    """
    Генерирует подпись для Robokassa.
    Строго соответствует официальному алгоритму: сортировка по алфавиту, точное совпадение имен.
    """
    shp = shp or {}
    # Сортируем по ключу (алфавитный порядок обязателен по требованиям Robokassa!)
    shp_part = ':'.join(f'{k}={v}' for k, v in sorted(shp.items()))

    if is_out:
        # Исходящий запрос (на оплату): MerchantLogin:OutSum:InvId[:Shp_param=value]:Password1
        base = f"{settings.ROBOKASSA_LOGIN}:{out_sum}:{inv_id}"
    else:
        # Входящий запрос (ResultURL/SuccessURL): OutSum:InvId[:Shp_param=value]:Password2
        base = f"{out_sum}:{inv_id}"

    # Если есть Shp_ параметры, добавляем их ПЕРЕД паролем
    if shp_part:
        base = f"{base}:{shp_part}"

    # Пароль всегда идет в самом конце
    base = f"{base}:{password}"

    # Выбираем алгоритм
    hash_algo = getattr(settings, 'ROBOKASSA_HASH_ALGO', 'sha256').lower()
    
    if hash_algo == 'sha256':
        return hashlib.sha256(base.encode('utf-8')).hexdigest()
    else:
        return hashlib.md5(base.encode('utf-8')).hexdigest()


def get_payment_url(order, shp_extra=None):
    """Формирует URL для редиректа клиента на оплату."""
    out_sum = f"{order.total:.2f}"
    inv_id = str(order.pk)
    description = f"Заказ №{order.pk} в магазине Правый Берег"
    
    # ВАЖНО: Ключи должны быть ИМЕННО с префиксом 'Shp_', как они будут в URL!
    shp = {'Shp_order_id': str(order.pk)}
    
    if shp_extra:
        for k, v in shp_extra.items():
            # Гарантируем, что все дополнительные ключи тоже имеют префикс Shp_
            key = k if k.startswith('Shp_') else f'Shp_{k}'
            shp[key] = v
    
    # Генерируем подпись, передавая словарь с правильными ключами 'Shp_...'
    signature = generate_signature(out_sum, inv_id, settings.ROBOKASSA_PASSWORD1, is_out=True, shp=shp)
    
    params = {
        'MerchantLogin': settings.ROBOKASSA_LOGIN,
        'OutSum': out_sum,
        'InvId': inv_id,
        'Description': description,
        'SignatureValue': signature,
        'Encoding': 'utf-8',
        'Culture': 'ru',
    }
    
    if settings.ROBOKASSA_TEST_MODE:
        params['IsTest'] = '1'
    
    # Добавляем Shp_ параметры в URL (они уже с правильными ключами)
    for k, v in shp.items():
        params[k] = v
        
    query = '&'.join(f'{k}={v}' for k, v in params.items())
    return f"{settings.ROBOKASSA_BASE_URL}?{query}"
