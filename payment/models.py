from django.db import models
from django.conf import settings


class Payment(models.Model):
    """Запись об оплате заказа через Robokassa"""
    STATUS_CHOICES = [
        ('pending', 'Ожидает оплаты'),
        ('paid', 'Оплачен'),
        ('failed', 'Ошибка оплаты'),
        ('cancelled', 'Отменён'),
    ]
    
    order = models.OneToOneField('orders.Order', on_delete=models.CASCADE, related_name='payment')
    robokassa_invoice_id = models.CharField('Номер счёта Robokassa', max_length=50, unique=True)
    amount = models.DecimalField('Сумма', max_digits=10, decimal_places=2)
    status = models.CharField('Статус', max_length=20, choices=STATUS_CHOICES, default='pending')
    payment_method = models.CharField('Способ оплаты', max_length=50, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField('Оплачен в', null=True, blank=True)
    
    class Meta:
        verbose_name = 'Платёж'
        verbose_name_plural = 'Платежи'
        ordering = ['-created_at']
    
    def __str__(self):
        return f'Платёж #{self.robokassa_invoice_id} — {self.amount} ₽ ({self.get_status_display()})'
