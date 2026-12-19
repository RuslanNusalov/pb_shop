import hashlib


def generate_signature(out_sum, inv_id, password, is_out=False, shp=None):
    """
    Формирует подпись Robokassa (SHA256).
    """
    parts = [str(out_sum), str(inv_id)]

    if shp:
        for key in sorted(shp.keys()):
            parts.append(str(shp[key]))

    parts.append(password)
    signature_string = ':'.join(parts)

    # ✅ SHA256 вместо MD5
    return hashlib.sha256(signature_string.encode('utf-8')).hexdigest()
