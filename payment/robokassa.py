import hashlib

from django.conf import settings


def generate_signature(out_sum, inv_id, password, is_out=True, shp=None):
    """
    Генерирует подпись для Robokassa (поддерживает MD5 и SHA256).
    
    is_out=True  — подпись для исходящего запроса (от нас к Robokassa), используется ПАРОЛЬ #1
    is_out=False — подпись для входящего запроса (от Robokassa к нам), используется ПАРОЛЬ #2
    """
    shp = shp or {}
    shp_part = ':'.join(f'{k}={v}' for k, v in sorted(shp.items()))
    
    if is_out:
        base = f"{settings.ROBOKASSA_LOGIN}:{out_sum}:{inv_id}:{password}"
    else:
        base = f"{out_sum}:{inv_id}:{password}:{settings.ROBOKASSA_LOGIN}"
    
    if shp_part:
        base = f"{base}:{shp_part}"
    
    # Выбираем алгоритм в зависимости от настроек
    hash_algo = getattr(settings, 'ROBOKASSA_HASH_ALGO', 'md5').lower()
    
    if hash_algo == 'sha256':
        return hashlib.sha256(base.encode('utf-8')).hexdigest()
    else:
        return hashlib.md5(base.encode('utf-8')).hexdigest()


def get_payment_url(order, shp_extra=None):
    """
    Формирует URL для редиректа клиента на оплату.
    """
    out_sum = f"{order.total:.2f}"
    inv_id = str(order.pk)
    description = f"Заказ №{order.pk} в магазине Правый Берег"
    
    shp = {'order_id': str(order.pk)}
    if shp_extra:
        shp.update(shp_extra)
    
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
    
    for k, v in shp.items():
        params[f'Shp_{k}'] = v
    
    query = '&'.join(f'{k}={v}' for k, v in params.items())
    return f"{settings.ROBOKASSA_BASE_URL}?{query}"
