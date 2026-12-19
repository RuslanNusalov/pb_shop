import hashlib


def generate_signature(out_sum, inv_id, password, is_out=False, shp=None):
    """
    Формирует подпись Robokassa.

    Формула: OutSum:InvId[:Shp_параметры]:Пароль
    Shp_ параметры добавляются в алфавитном порядке ключей.

    Args:
        out_sum: сумма платежа (строка или число)
        inv_id: номер заказа
        password: пароль магазина (#1, #2 или #3)
        is_out: False — подпись от Robokassa (входящая), True — наша (исходящая)
        shp: dict с параметрами Shp_ (опционально)

    Returns:
        str: MD5-хеш подписи в нижнем регистре
    """
    parts = [str(out_sum), str(inv_id)]

    if shp:
        # Shp_ параметры добавляются в алфавитном порядке
        for key in sorted(shp.keys()):
            parts.append(str(shp[key]))

    parts.append(password)
    signature_string = ':'.join(parts)

    return hashlib.md5(signature_string.encode('utf-8')).hexdigest()
