# ==========================================
# 📦 КОНСТАНТЫ УПАКОВКИ
# ==========================================
# Вес пустой упаковки (в граммах)
PACKAGING_WEIGHT_GRAMS = 50  # Курьер-пакет. Для коробки поставь 200

# Коэффициент сжатия одежды в пакете (1.0 = без сжатия, 0.85 = 15% сжатие)
# Одежда мягкая и сжимается под своим весом в пакете
CLOTHING_COMPRESSION_RATIO = 0.85

# Минимальная высота упаковки (даже для 1 футболки пакет имеет толщину)
MIN_PACKAGE_HEIGHT_CM = 3

# Габариты по умолчанию для каждой категории (вес в КГ, размеры в СМ)
CATEGORY_DIMENSIONS = {
    'futbolki': {
        'weight_kg': 0.35,
        'length_cm': 28,
        'width_cm': 30,
        'height_cm': 2,
    },
    'futbolki-oversize': {
        'weight_kg': 0.35,
        'length_cm': 28,
        'width_cm': 30,
        'height_cm': 2,
    },
    'svitshot': {              
        'weight_kg': 0.40,
        'length_cm': 28,
        'width_cm': 30,
        'height_cm': 5,
    },
    'hudi': {
        'weight_kg': 0.50,
        'length_cm': 35,
        'width_cm': 35,
        'height_cm': 7,
    },
    'detskie-futbolki' : {
        'weight_kg': 0.30,
        'length_cm': 20,
        'width_cm': 20,
        'height_cm': 3,
    },
}

# Дефолтные габариты, если категория товара не найдена в списке выше
DEFAULT_DIMENSIONS = {
    'weight_kg': 0.50,
        'length_cm': 35,
        'width_cm': 35,
        'height_cm': 7,
}
