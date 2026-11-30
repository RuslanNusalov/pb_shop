from django.urls import path

from . import views

app_name = 'payment'

urlpatterns = [
    # ==========================================
    # ROBOKASSA (основные маршруты)
    # ==========================================
    path('instructions/<int:order_id>/', views.payment_instructions, name='payment_instructions'),
    path('robokassa/result/', views.robokassa_result, name='robokassa_result'),
    path('success/', views.payment_success, name='payment_success'),
    path('fail/', views.payment_fail, name='payment_fail'),
    
    # Debug (удалить после тестирования!)
    path('debug/signature/', views.debug_signature, name='debug_signature'),
    path('clear-cache-temp/', views.clear_cache_temp, name='clear_cache_temp'),
    
    # ==========================================
    # LEGACY: старые маршруты (для обратной совместимости)
    # ==========================================
    path('orders/<int:order_id>/instructions/', views.legacy_payment_instructions, name='legacy_instructions'),
    path('orders/<int:order_id>/upload-proof/', views.upload_payment_proof, name='upload_proof'),
    path('orders/<int:order_id>/success/', views.legacy_payment_success, name='legacy_success'),
    path('orders/<int:order_id>/expired/', views.payment_expired, name='payment_expired'),
]