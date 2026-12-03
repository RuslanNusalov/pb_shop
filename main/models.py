import io

from django.core.files.base import ContentFile
from django.db import models
from django.utils.text import slugify
from PIL import Image


def resize_image(image_field, target_size=(900, 1200)):
    """
    Вспомогательная функция для изменения размера изображения.
    """
    if not image_field:
        return
    
    # Открываем изображение
    img = Image.open(image_field)
    
    img.thumbnail(target_size, Image.Resampling.LANCZOS)

    # Конвертируем в RGB, если это PNG с прозрачностью, чтобы сохранить как JPEG (это сильно экономит место)
    if img.mode != 'RGB':
        img = img.convert('RGB')

    # Сохраняем обработанное изображение в память
    image_io = io.BytesIO()
    # quality=85 — золотой стандарт: глаз не видит разницы, а вес файла падает в 3-5 раз
    img.save(image_io, format='JPEG', quality=85)
    
    # Заменяем оригинальный файл на обработанный (save=False, чтобы не вызывать рекурсию)
    image_field.save(image_field.name, ContentFile(image_io.getvalue()), save=False)


class Category(models.Model):
    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=120, unique=True)
    is_active = models.BooleanField(default=True, help_text="Скрыть категорию с сайта")

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)
    
    class Meta:
        verbose_name = "Категория"
        verbose_name_plural = "Категории"

    def __str__(self):
        return self.name


class Size(models.Model):
    name = models.CharField(max_length=20)

    class Meta:
        verbose_name = "Размер"
        verbose_name_plural = "Размеры"

    def __str__(self):
        return self.name


class Product(models.Model):
    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=120, unique=True, blank=True)
    category = models.ForeignKey(
        Category, on_delete=models.CASCADE, related_name='products'
    )
    color = models.CharField(max_length=80)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    description = models.TextField(blank=True)
    main_image = models.ImageField(
        upload_to='products/main/', 
        max_length=255, 
        verbose_name='Главное изображение'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    is_active = models.BooleanField(default=True)

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        
        if self.main_image and self._should_resize_image():
            resize_image(self.main_image)
            
        super().save(*args, **kwargs)
    
    def _should_resize_image(self):
        """
        Проверяет, нужно ли ресайзить изображение.
        Возвращает True только если:
        1. Товар новый (нет в базе)
        2. Или поле main_image реально изменилось
        """
        # Если товар новый — ресайзим
        if self.pk is None:
            return True
        
        try:
            # Берём старое значение из базы
            old_instance = Product.objects.get(pk=self.pk)
            # Сравниваем имена файлов (если имя изменилось — файл новый)
            return old_instance.main_image.name != self.main_image.name
        except Product.DoesNotExist:
            return True

    class Meta:
        verbose_name = "Товар"
        verbose_name_plural = "Товары"

    def __str__(self):
        return self.name


class ProductSize(models.Model):
    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, related_name='product_sizes'
    )
    size = models.ForeignKey(Size, on_delete=models.CASCADE)
    stock = models.PositiveIntegerField(default=0)
    ozon_sku = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        verbose_name="Ozon SKU",
        help_text="Числовой SKU товара на Ozon для этого размера (для расчёта доставки и отправки заказов)"
    )
    

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['product', 'size'], name='unique_product_size')
        ]

    def __str__(self):
        return f"{self.size.name} ({self.stock} in stock) for {self.product.name}"


class ProductImage(models.Model):
    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, related_name='images'
    )
    image = models.ImageField(
        upload_to='products/extra/',
        max_length=255,
        verbose_name="Дополнительное изображение"
    )

    def save(self, *args, **kwargs):
        # 🔥 Ресайзим только при реальном изменении
        if self.image and self._should_resize_image():
            resize_image(self.image)
        super().save(*args, **kwargs)
    
    def _should_resize_image(self):
        if self.pk is None:
            return True
        try:
            old_instance = ProductImage.objects.get(pk=self.pk)
            return old_instance.image.name != self.image.name
        except ProductImage.DoesNotExist:
            return True

    class Meta:
        ordering = ['id']


class Banner(models.Model):
    title = models.CharField("Заголовок", max_length=255)
    subtitle = models.TextField("Подзаголовок", blank=True)
    image = models.ImageField("Изображение", upload_to='banners/')
    button_text = models.CharField("Текст кнопки", max_length=50, default="ПОДРОБНЕЕ")
    link = models.CharField("Ссылка (URL или slug)", max_length=255, default="/")
    order = models.PositiveIntegerField("Порядок", default=0, help_text="Меньшее число = раньше")
    is_active = models.BooleanField("Активен", default=True)

    def save(self, *args, **kwargs):
        # Применяем изменение размера к изображениям баннеров
        if self.image:
            resize_image(self.image)
        super().save(*args, **kwargs)

    class Meta:
        verbose_name = "Баннер"
        verbose_name_plural = "Баннеры"
        ordering = ['order']

    def __str__(self):
        return self.title