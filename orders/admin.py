from django.contrib import admin
from django.utils import timezone
from django.utils.html import mark_safe

from .models import Order, OrderItem


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    readonly_fields = ('product', 'product_size', 'quantity', 'price')


def mark_paid(modeladmin, request, queryset):
    queryset.update(status='paid')
mark_paid.short_description = 'Отметить как оплаченные'

def mark_expired(modeladmin, request, queryset):
    queryset.update(status='expired')
mark_expired.short_description = 'Отметить как просроченные'

def mark_processing(modeladmin, request, queryset):
    queryset.update(status='processing')
mark_processing.short_description = 'Отметить как "В обработке"'


def set_fbo(modeladmin, request, queryset):
    """Отметить заказы как FBO (Ozon доставит сам)"""
    updated = queryset.update(delivery_schema='FBO')
    modeladmin.message_user(request, f'✅ {updated} заказов помечены как FBO (Ozon доставит сам)')
set_fbo.short_description = '🏷️ Пометить как FBO (Ozon сам)'

def set_fbs(modeladmin, request, queryset):
    """Отметить заказы как FBS (продавец отправляет)"""
    updated = queryset.update(delivery_schema='FBS')
    modeladmin.message_user(request, f'✅ {updated} заказов помечены как FBS (нужно везти в пункт приёма)')
set_fbs.short_description = '🏷️ Пометить как FBS (везти самому)'


from django.contrib import admin
from django.utils import timezone
from django.utils.html import mark_safe

from .models import Order, OrderItem


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    readonly_fields = ('product', 'product_size', 'quantity', 'price')


def mark_paid(modeladmin, request, queryset):
    queryset.update(status='paid')
mark_paid.short_description = 'Отметить как оплаченные'

def mark_expired(modeladmin, request, queryset):
    queryset.update(status='expired')
mark_expired.short_description = 'Отметить как просроченные'

def mark_processing(modeladmin, request, queryset):
    queryset.update(status='processing')
mark_processing.short_description = 'Отметить как "В обработке"'


def set_fbo(modeladmin, request, queryset):
    """Отметить заказы как FBO (Ozon доставит сам)"""
    updated = queryset.update(delivery_schema='FBO')
    modeladmin.message_user(request, f'✅ {updated} заказов помечены как FBO (Ozon доставит сам)')
set_fbo.short_description = '🏷️ Пометить как FBO (Ozon сам)'

def set_fbs(modeladmin, request, queryset):
    """Отметить заказы как FBS (продавец отправляет)"""
    updated = queryset.update(delivery_schema='FBS')
    modeladmin.message_user(request, f'✅ {updated} заказов помечены как FBS (нужно везти в пункт приёма)')
set_fbs.short_description = '🏷️ Пометить как FBS (везти самому)'


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = [
        'pk', 'user', 'full_name', 'status', 
        'delivery_method', 'delivery_schema_badge', 'delivery_provider',
        'total', 'payment_deadline_display', 'created_at'
    ]
    list_filter = ('status', 'delivery_method', 'delivery_provider', 'delivery_schema', 'created_at', 'promo_code')
    search_fields = ('user__email', 'first_name', 'last_name', 'payment_reference', 'email')
    date_hierarchy = 'created_at'
    
    # 🔥 delivery_schema НЕ в readonly — менеджер может редактировать вручную
    readonly_fields = [
        'apiship_order_id',
        'ozon_tariff_id', 'cdek_tariff_id', 'delivery_cost'
    ]
    inlines = [OrderItemInline]
    
    # ✅ ОДНО ОПРЕДЕЛЕНИЕ actions
    actions = [mark_paid, mark_expired, mark_processing, set_fbo, set_fbs]
    ordering = ('-created_at',)

    fieldsets = (
        ('Клиент и доставка', {
            'fields': ('user', 'first_name', 'last_name', 'email', 'phone',
                       'address', 'city', 'region', 'postal_code', 'special_instructions')
        }),
        ('Финансы и промокоды', {
            'fields': ('subtotal', 'promo_discount', 'promo_code', 'total', 'delivery_cost')
        }),
        ('Оплата и статус', {
            'fields': ('status', 'payment_reference', 'paid_at', 'expires_at', 'payment_screenshot')
        }),
        ('Доставка и интеграции', {
            'fields': (
                'delivery_method', 'delivery_provider', 'delivery_schema',  # ✅ Редактируемое
                'ozon_point_id', 'ozon_point_name', 'ozon_tariff_id',
                'cdek_point_id', 'cdek_point_name', 'cdek_tariff_id',
                'apiship_order_id'
            ),
            'classes': ('collapse',),
            'description': 'Технические поля интеграции с ApiShip/Ozon/СДЭК. Схема доставки (FBO/FBS) определяется автоматически, но может быть изменена вручную.'
        }),
    )

    def get_readonly_fields(self, request, obj=None):
        if obj and obj.pk:
            return list(self.readonly_fields) + [
                'user', 'first_name', 'last_name', 'email', 'phone',
                'address', 'city', 'region', 'postal_code', 'special_instructions',
                'subtotal', 'promo_discount', 'total', 'promo_code',
                'delivery_method', 'delivery_provider', 'delivery_cost'
            ]
        return self.readonly_fields

    @admin.display(description='ФИО', ordering='last_name')
    def full_name(self, obj):
        return f"{obj.first_name} {obj.last_name}".strip() or "—"

    @admin.display(description='Схема')
    def delivery_schema_badge(self, obj):
        """Цветной бейдж для схемы доставки"""
        schema = getattr(obj, 'delivery_schema', None)
        if schema == 'FBO':
            return mark_safe('<span style="background:#dbeafe; color:#1e40af; padding:2px 8px; border-radius:4px; font-weight:bold;">FBO</span>')
        elif schema == 'FBS':
            return mark_safe('<span style="background:#fef3c7; color:#92400e; padding:2px 8px; border-radius:4px; font-weight:bold;">FBS</span>')
        return mark_safe('<span style="color:#9ca3af;">—</span>')

    @admin.display(description='⏱ ТАЙМЕР')
    def payment_deadline_display(self, obj):
        """
        Обратный отсчёт до истечения срока оплаты.
        Только для pending — для остальных прочерк.
        """
        if obj.status != 'pending':
            return mark_safe('<span style="color:#9ca3af;">—</span>')
        
        if not obj.expires_at:
            return mark_safe('<span style="color:#9ca3af;">нет срока</span>')
        
        remaining = obj.expires_at - timezone.now()
        
        if remaining.total_seconds() <= 0:
            hours_over = abs(int(remaining.total_seconds() // 3600))
            return mark_safe(
                f'<span style="color:#dc2626;font-weight:bold;">⚠️ +{hours_over}ч (cron?)</span>'
            )
        
        hours = int(remaining.total_seconds() // 3600)
        minutes = int((remaining.total_seconds() % 3600) // 60)
        
        if hours > 12:
            color = '#16a34a'
        elif hours > 2:
            color = '#ca8a04'
        else:
            color = '#dc2626'
        
        return mark_safe(
            f'<span style="color:{color};font-weight:bold;">⏱ {hours}ч {minutes}м</span>'
        )