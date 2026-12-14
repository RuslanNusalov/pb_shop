from django.core.management.base import BaseCommand
from django.db.models import F
from django.utils import timezone

from cart.models import PromoCode
from main.models import ProductSize
from orders.models import Order


class Command(BaseCommand):
    help = 'Отменяет просроченные неоплаченные заказы и возвращает остатки'

    def handle(self, *args, **options):
        expired_orders = Order.objects.filter(
            status='pending',
            expires_at__lt=timezone.now()
        )
        
        count = 0
        for order in expired_orders:
            # Возвращаем остатки
            for item in order.items.select_related('product_size'):
                ProductSize.objects.filter(pk=item.product_size_id).update(
                    stock=F('stock') + item.quantity
                )
            
            # Возвращаем счётчик промокода
            if order.promo_code_id:
                PromoCode.objects.filter(pk=order.promo_code_id).update(
                    usage_count=F('usage_count') - 1
                )
            
            order.status = 'expired'
            order.save(update_fields=['status'])
            count += 1
            self.stdout.write(f"⏰ Заказ #{order.pk} помечен как просроченный")
        
        self.stdout.write(
            self.style.SUCCESS(f'✅ Отменено заказов: {count}')
        )