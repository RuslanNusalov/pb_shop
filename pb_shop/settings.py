"""
Django settings for pb_shop project.
"""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent

# 🔐 Безопасность
SECRET_KEY = os.getenv('SECRET_KEY', 'django-insecure-change-me')
if not SECRET_KEY:
    raise ImproperlyConfigured('SECRET_KEY environment variable is required')

DEBUG = os.getenv('DEBUG', 'False').lower() == 'true'

ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv('ALLOWED_HOSTS', '127.0.0.1,localhost').split(',')
    if host.strip()
]

# 📦 Приложения
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'main',
    'cart',
    'users',
    'orders',
    'payment',
    'wishlist',
]

# 🔄 Middleware (Whitenoise только один раз!)
MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',  # ← Один раз, в нужном месте
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'cart.middleware.CartMiddleware',
]

ROOT_URLCONF = 'pb_shop.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.template.context_processors.csrf',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'cart.context_processors.cart_processor',
                'main.context_processors.global_wishlist_count',
                'main.context_processors.global_categories',
            ],
        },
    },
]

WSGI_APPLICATION = 'pb_shop.wsgi.application'

# 🗄️ База данных (ЕДИНЫЙ блок с поддержкой Amvera и локалки)
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        
        # Amvera переменные (PG*) с фоллбэком на локальные (POSTGRES_*)
        'NAME': os.getenv('PGDATABASE', os.getenv('POSTGRES_DB', 'pb_shop')),
        'USER': os.getenv('PGUSER', os.getenv('POSTGRES_USER', 'pb_shop')),
        'PASSWORD': os.getenv('PGPASSWORD', os.getenv('POSTGRES_PASSWORD', 'pb_shop')),
        'HOST': os.getenv('PGHOST', os.getenv('POSTGRES_HOST', 'localhost')),
        'PORT': os.getenv('PGPORT', os.getenv('POSTGRES_PORT', '5432')),
        
        # Оптимизация для продакшена
        'ATOMIC_REQUESTS': True,
        'CONN_MAX_AGE': 600,
        'CONN_HEALTH_CHECKS': True,
    }
}

# 🔐 Валидация паролей
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# 🌍 Интернационализация
LANGUAGE_CODE = 'ru'
TIME_ZONE = 'Europe/Moscow'
USE_I18N = True
USE_TZ = True
DATE_FORMAT = 'd.m.Y'
DATETIME_FORMAT = 'd.m.Y H:i'

# 📁 Статика и медиа
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'

# ✅ Динамический путь (Django сам вычислит /app/static)
STATICFILES_DIRS = [
    BASE_DIR / 'static',
]

# Стандартные сборщики
STATICFILES_FINDERS = [
    'django.contrib.staticfiles.finders.FileSystemFinder',
    'django.contrib.staticfiles.finders.AppDirectoriesFinder',
]

MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'  # Для Amvera: смонтируй /app/media в Storage

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# 🍪 Сессии и авторизация
SESSION_COOKIE_AGE = 86400  # 1 день
SESSION_SAVE_EVERY_REQUEST = True
AUTH_USER_MODEL = 'users.CustomUser'
LOGIN_URL = '/users/login/'
LOGIN_REDIRECT_URL = 'users:profile'
LOGOUT_REDIRECT_URL = 'main:index'

# 🛡️ CSRF и безопасность
CSRF_TRUSTED_ORIGINS = [
    'https://spbpb.ru',
    'https://www.spbpb.ru',
    'http://spbpb.ru',       # Добавлено для тестов, пока нет HTTPS
    'http://www.spbpb.ru',   # Добавлено для тестов, пока нет HTTPS
    'https://*.amvera.tech', # Новая инфраструктура
]


# ⚡ Продакшен-настройки (только если DEBUG=False)
if not DEBUG:
    STORAGES = {
        "default": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
        },
        "staticfiles": {
            # ✅ БЕЗ MANIFEST (надежнее, не падает при ошибках collectstatic)
            "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
        },
    }
    
    # Не строгий режим
    WHITENOISE_MANIFEST_STRICT = False 
    
    # ️ Включи эти настройки ПОЗЖЕ, когда убедимся, что сайт работает:
    # CSRF_COOKIE_SECURE = True
    # SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SAMESITE = 'Lax'
    SESSION_COOKIE_SAMESITE = 'Lax'


# ==========================================================
# 🔑 OZON DELIVERY API CREDENTIALS
# ==========================================================
OZON_OAUTH_CLIENT_ID = os.getenv('OZON_OAUTH_CLIENT_ID', '')
OZON_OAUTH_CLIENT_SECRET = os.getenv('OZON_OAUTH_CLIENT_SECRET', '')
OZON_OAUTH_REDIRECT_URI = os.getenv('OZON_OAUTH_REDIRECT_URI', '')

OZON_WAREHOUSE_ID = int(os.getenv('OZON_WAREHOUSE_ID', '1020002417800000'))

OZON_TEST_SKU = os.getenv('OZON_TEST_SKU', '')


DADATA_API_KEY = os.getenv('DADATA_API_KEY', '')
DADATA_API_SECTER_KEY = os.getenv('DADATA_API_SECTER_KEY', '')


APISHIP_TOKEN = os.getenv('APISHIP_TOKEN', '')
APISHIP_ACCOUNT_ID = os.getenv('APISHIP_ACCOUNT_ID', '')

APISHIP_SENDER_CITY = os.getenv('APISHIP_SENDER_CITY', '')


# Robokassa
ROBOKASSA_LOGIN = os.getenv('ROBOKASSA_LOGIN', '')
ROBOKASSA_PASSWORD1 = os.getenv('ROBOKASSA_PASSWORD1', '')  # Для клиента
ROBOKASSA_PASSWORD2 = os.getenv('ROBOKASSA_PASSWORD2', '')  # Для сервера
ROBOKASSA_PASSWORD3 = os.getenv('ROBOKASSA_PASSWORD3', '')  # SuccessURL/FailURL
ROBOKASSA_TEST_MODE = os.getenv('ROBOKASSA_TEST_MODE', '1') == '1'
ROBOKASSA_HASH_ALGO = os.getenv('ROBOKASSA_HASH_ALGO', 'sha256').lower()  # md5 или sha256
ROBOKASSA_BASE_URL = 'https://auth.robokassa.ru/Merchant/Index.aspx'

# Настройки для чеков Robokassa (54-ФЗ)
ROBOKASSA_RECEIPT_SNO = os.getenv('ROBOKASSA_RECEIPT_SNO', 'usn_income')  # osn | usn_income | usn_income_outcome | patent | esn
ROBOKASSA_RECEIPT_TAX = os.getenv('ROBOKASSA_RECEIPT_TAX', 'none')  # none | vat0 | vat10 | vat20 | vat110 | vat120
ROBOKASSA_RECEIPT_ENABLED = os.getenv('ROBOKASSA_RECEIPT_ENABLED', 'True').lower() == 'true'

