import logging
import re

import requests
from django.conf import settings

logger = logging.getLogger(__name__)


def normalize_phone_for_ozon(phone: str) -> str:
    """
    Приводит телефон к формату Ozon Seller API: 7XXXXXXXXXX (11 цифр без +).
    - Убирает все нецифровые символы
    - Если начинается с 8 → меняем на 7
    - Если 10 цифр (без кода страны) → добавляем 7 в начало
    - Если уже 11 цифр и начинается с 7 → оставляем как есть
    - Возвращает пустую строку, если номер невалиден
    """
    if not phone:
        return ''
    
    # Убираем всё, кроме цифр
    digits = re.sub(r'\D', '', str(phone))
    
    # Если начинается с 8 (российский формат) → меняем на 7
    if digits.startswith('8') and len(digits) == 11:
        digits = '7' + digits[1:]
    
    # Если 10 цифр (без кода страны) → добавляем 7
    elif len(digits) == 10:
        digits = '7' + digits
    
    # Проверяем, что это валидный российский номер
    if len(digits) == 11 and digits.startswith('7'):
        return digits
    
    return ''


class ApiShipClient:
    def __init__(self):
        self.token = getattr(settings, 'APISHIP_TOKEN', '')
        self.base_url = "https://api.apiship.ru/v1"
        
        # Подробная диагностика
        if self.token:
            logger.info(f"✅ ApiShip токен найден: {self.token[:10]}... (длина: {len(self.token)})")
        else:
            logger.error(f"❌ APISHIP_TOKEN пуст! settings.APISHIP_TOKEN = '{getattr(settings, 'APISHIP_TOKEN', 'НЕ НАЙДЕНО')}'")
            # Попробуем прочитать напрямую из os.environ
            import os
            env_token = os.environ.get('APISHIP_TOKEN', '')
            logger.error(f"❌ os.environ APISHIP_TOKEN = '{env_token[:10] if env_token else 'ПУСТО'}...'")

    def _get_headers(self):
        return {
            "Authorization": self.token,  # БЕЗ "Bearer" — согласно документации!
            "Content-Type": "application/json",
            "Accept": "application/json"
        }

    def get_pvz_list(self, city, service="ozonlog", limit=500, offset=0):
        url = f"{self.base_url}/lists/points"
        filter_str = f"city={city};providerKey={service};availableOperation=[2,3]"
        params = {"limit": limit, "offset": offset, "filter": filter_str}
        try:
            logger.info(f"📤 ApiShip ПВЗ: city={city}, offset={offset}")
            response = requests.get(url, params=params, headers=self._get_headers(), timeout=20)
            response.raise_for_status()
            return response.json()
        except requests.exceptions.HTTPError as e:
            logger.error(f"❌ ApiShip HTTP {e.response.status_code}: {e.response.text[:300]}")
            return {"error": f"HTTP {e.response.status_code}"}
        except Exception as e:
            logger.error(f"❌ ApiShip ошибка: {e}")
            return {"error": str(e)}

    def calculate_delivery(self, service, sender_city, receiver_city, receiver_point_id, items):
        url = f"{self.base_url}/calculator"

        # Собираем places и общий вес (в граммах)
        places = []
        total_weight = 0
        for item in items:
            try:
                weight_g = max(int(float(item.get("weight", 0.5)) * 1000), 1)
                qty = max(int(item.get("quantity", 1)), 1)
                length = max(int(item.get("length", 20)), 1)
                width = max(int(item.get("width", 15)), 1)
                height = max(int(item.get("height", 10)), 1)
            except (ValueError, TypeError):
                weight_g, qty, length, width, height = 500, 1, 20, 15, 10
            for _ in range(qty):
                places.append({"length": length, "width": width, "height": height, "weight": weight_g})
                total_weight += weight_g

        if not places:
            places = [{"length": 20, "width": 15, "height": 10, "weight": 500}]
            total_weight = 500

        payload = {
            "providerKey": service,
            "from": {"city": sender_city},
            "to": {"city": receiver_city, "pointId": int(receiver_point_id)},
            "weight": total_weight,
            "places": places,
        }

        try:
            logger.info(f"📤 ApiShip запрос расчёта: {payload}")
            response = requests.post(url, json=payload, headers=self._get_headers(), timeout=15)
            logger.info(f"📥 ApiShip ответ расчёта: {response.text[:1000]}")
            response.raise_for_status()
            return response.json()
        except requests.exceptions.HTTPError as e:
            logger.error(f"❌ ApiShip HTTP ошибка: {e.response.status_code} - {e.response.text}")
            return {"error": f"HTTP {e.response.status_code}: {e.response.text[:200]}"}
        except Exception as e:
            logger.error(f"❌ ApiShip ошибка: {e}")
            return {"error": str(e)}

    def get_all_pvz(self, city, service="ozonlog", max_points=3000, hide_postamats=False):
        """Тянет все ПВЗ города постранично (для локального поиска по улице)."""
        all_rows = []
        offset = 0
        page = 500

        while offset < max_points:
            data = self.get_pvz_list(city=city, service=service, limit=page, offset=offset)
            if 'error' in data:
                return data if not all_rows else {'rows': all_rows, 'meta': {'total': len(all_rows)}}

            rows = data.get('rows', [])
            # 🔥 ФИЛЬТРАЦИЯ: если флаг True, убираем постаматы
            if hide_postamats:
                filtered_rows = []
                for r in rows:
                    # Проверяем тип доставки или название
                    delivery_type = str(r.get('delivery_type', '')).upper()
                    name = str(r.get('name', '')).upper()
                    
                    if 'POSTAMAT' in delivery_type or 'BOX' in name:
                        continue # Пропускаем постамат
                        
                    filtered_rows.append(r)
                rows = filtered_rows
            all_rows.extend(rows)

            total = (data.get('meta') or {}).get('total', 0)
            offset += len(rows)
            if not rows or offset >= total:
                break

        return {'rows': all_rows, 'meta': {'total': len(all_rows)}}


    def get_available_tariffs(self, point_out_id, weight, length, width, height, 
                          receiver_city="Санкт-Петербург", provider_key="ozonlog"):
        """
        Получает список доступных тарифов для конкретного ПВЗ через калькулятор ApiShip.
        Полностью соответствует документации: https://apiship.ru/docs/api/calculator/
        
        Args:
            point_out_id: ID пункта выдачи
            weight: вес в граммах
            length, width, height: габариты в см
            receiver_city: город получателя
            provider_key: ключ провайдера ('ozonlog' или 'cdek')
        
        Returns:
            list: список тарифов (пустой список, если нет тарифов или ошибка)
        """
        url = f"{self.base_url}/calculator"
        
        payload = {
            # providerKeys — это МАССИВ
            "providerKeys": [provider_key],
            
            # Полная структура FROM (ваш склад отправления)
            "from": {
                "countryCode": "RU",
                "region": "Санкт-Петербург",
                "city": "Санкт-Петербург"
            },
            
            # Полная структура TO (ПВЗ назначения)
            "to": {
                "countryCode": "RU",
                "region": receiver_city,
                "city": receiver_city,
                "pointId": int(point_out_id)
            },
            
            # Общие параметры
            "weight": int(weight),
            "assessedCost": 100,
            "codCost": 0,
            
            # Типы забора: 2 = drop-off (сдача в пункт) — только то, что используем в заказе
            "pickupTypes": [2],
            
            # Типы доставки: 2 = в ПВЗ
            "deliveryTypes": [2],
            
            # Габариты (в CM, вес в GRAMS)
            "places": [{
                "length": int(length),
                "width": int(width),
                "height": int(height),
                "weight": int(weight)
            }]
        }
        
        try:
            logger.info(f"📤 ApiShip calculator для ПВЗ {point_out_id} (провайдер: {provider_key}, вес {weight}г, {length}×{width}×{height}см)")
            response = requests.post(url, json=payload, headers=self._get_headers(), timeout=20)
            
            logger.info(f"📥 ApiShip статус: {response.status_code}")
            
            if response.status_code != 200:
                logger.error(f"❌ ApiShip HTTP {response.status_code}: {response.text[:500]}")
                return []  # ✅ Возвращаем пустой список
            
            data = response.json()
            logger.info(f"📥 Ключи ответа: {list(data.keys())}")
            
            # ПАРСИНГ ОТВЕТА согласно документации
            # Тарифы находятся в: deliveryToPoint[].tariffs[]
            all_tariffs = []
            
            delivery_to_point = data.get('deliveryToPoint', [])
            if delivery_to_point:
                for provider_block in delivery_to_point:
                    # Фильтруем по переданному provider_key
                    if provider_block.get('providerKey') == provider_key:
                        tariffs = provider_block.get('tariffs', [])
                        all_tariffs.extend(tariffs)
            
            logger.info(f"📋 Найдено тарифов для {provider_key}: {len(all_tariffs)}")
            
            if all_tariffs:
                logger.info(f"📋 Первый тариф: ID={all_tariffs[0].get('tariffId')}, "
                        f"название={all_tariffs[0].get('tariffName')}, "
                        f"стоимость={all_tariffs[0].get('deliveryCost')}₽")
            
            return all_tariffs
            
        except Exception as e:
            logger.error(f"❌ Ошибка получения тарифов: {e}")
            return []  # ✅ Возвращаем пустой список вместо None

            
    def create_order(self, order_data):
        """
        Создает заказ в ApiShip (включая Ozon Log).
        order_data должен содержать структуру, соответствующую документации ApiShip.
        """
        url = f"{self.base_url}/orders"
        
        try:
            logger.info(f"📤 ApiShip создание заказа: clientNumber={order_data['order'].get('clientNumber')}")
            response = requests.post(url, json=order_data, headers=self._get_headers(), timeout=30)
            
            # ApiShip иногда возвращает 200 даже с ошибкой внутри JSON, проверяем это
            result = response.json()
            
            if 'orderId' in result:
                logger.info(f"✅ Заказ успешно создан в ApiShip, orderId: {result['orderId']}")
                return {"success": True, "data": result}
            else:
                logger.error(f"❌ ApiShip вернул ошибку при создании заказа: {result}")
                return {"success": False, "error": result.get('message', 'Неизвестная ошибка ApiShip'), "details": result}
                
        except requests.exceptions.HTTPError as e:
            logger.error(f"❌ ApiShip HTTP ошибка при создании заказа: {e.response.status_code} - {e.response.text}")
            return {"success": False, "error": f"HTTP {e.response.status_code}", "details": e.response.text}
        except Exception as e:
            logger.error(f"❌ ApiShip исключение при создании заказа: {e}")
            return {"success": False, "error": str(e)}


    def get_order_details(self, order_id):
        """
        Получает полную информацию о заказе ApiShip, включая splits и delivery_schema.
        
        Args:
            order_id: ID заказа (число или строка)
        
        Returns:
            dict: {'success': bool, 'data': dict, 'error': str|None}
        """
        try:
            url = f"{self.base_url}/orders/{order_id}"
            response = requests.get(url, headers=self._get_headers(), timeout=15)
            
            if response.status_code != 200:
                logger.error(f"❌ ApiShip get_order_details HTTP {response.status_code}: {response.text[:500]}")
                return {'success': False, 'data': {}, 'error': f'HTTP {response.status_code}'}
            
            data = response.json()
            logger.info(f"📥 ApiShip get_order_details: ключи = {list(data.keys())}")
            return {'success': True, 'data': data, 'error': None}
            
        except Exception as e:
            logger.exception(f"💥 Ошибка получения деталей заказа: {e}")
            return {'success': False, 'data': {}, 'error': str(e)}