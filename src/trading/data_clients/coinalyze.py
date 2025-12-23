from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, Optional

import httpx
import numpy as np


class CoinalyzeClient:
    """
    Клиент для Coinalyze API (open interest / liquidations / funding).
    
    Документация API: https://api.coinalyze.net/v1/doc/
    
    Основные эндпоинты:
    - /open-interest-history - история OI
    - /funding-rate-history - история funding rate
    - /liquidation-history - история ликвидаций
    - /long-short-ratio-history - история L/S ratio
    
    Требования:
    - API ключ передается в заголовке 'api_key' (не X-API-KEY!)
    - Символы указываются в формате: BTCUSD.6 (Bybit BTCUSDT) или BTCUSD_PERP.A (агрегированные)
    
    Rate Limiting:
    - Семафор ограничивает параллельные запросы
    - Throttle добавляет задержку между запросами
    """

    # Маппинг символов Bybit -> Coinalyze (РАСШИРЕННЫЙ)
    SYMBOL_MAP = {
        # Топ-10
        "BTCUSDT": "BTCUSD_PERP.A",
        "ETHUSDT": "ETHUSD_PERP.A",
        "SOLUSDT": "SOLUSD_PERP.A",
        "XRPUSDT": "XRPUSD_PERP.A",
        "DOGEUSDT": "DOGEUSD_PERP.A",
        "ADAUSDT": "ADAUSD_PERP.A",
        "BNBUSDT": "BNBUSD_PERP.A",
        "AVAXUSDT": "AVAXUSD_PERP.A",
        "LINKUSDT": "LINKUSD_PERP.A",
        "TRXUSDT": "TRXUSD_PERP.A",
        # 11-25
        "DOTUSDT": "DOTUSD_PERP.A",
        "LTCUSDT": "LTCUSD_PERP.A",
        "MATICUSDT": "MATICUSD_PERP.A",
        "UNIUSDT": "UNIUSD_PERP.A",
        "ATOMUSDT": "ATOMUSD_PERP.A",
        "NEARUSDT": "NEARUSD_PERP.A",
        "APTUSDT": "APTUSD_PERP.A",
        "AAVEUSDT": "AAVEUSD_PERP.A",
        "OPUSDT": "OPUSD_PERP.A",
        "ARBUSDT": "ARBUSD_PERP.A",
        "SUIUSDT": "SUIUSD_PERP.A",
        "ICPUSDT": "ICPUSD_PERP.A",
        "XLMUSDT": "XLMUSD_PERP.A",
        "BCHUSDT": "BCHUSD_PERP.A",
        "ETCUSDT": "ETCUSD_PERP.A",
        # 26-50
        "FILUSDT": "FILUSD_PERP.A",
        "HBARUSDT": "HBARUSD_PERP.A",
        "INJUSDT": "INJUSD_PERP.A",
        "ALGOUSDT": "ALGOUSD_PERP.A",
        "FTMUSDT": "FTMUSD_PERP.A",
        "SANDUSDT": "SANDUSD_PERP.A",
        "MANAUSDT": "MANAUSD_PERP.A",
        "AXSUSDT": "AXSUSD_PERP.A",
        "GALAUSDT": "GALAUSD_PERP.A",
        "CRVUSDT": "CRVUSD_PERP.A",
        "LDOUSDT": "LDOUSD_PERP.A",
        "DYDXUSDT": "DYDXUSD_PERP.A",
        "COMPUSDT": "COMPUSD_PERP.A",
        # Новые монеты
        "ENAUSDT": "ENAUSD_PERP.A",
        "SEIUSDT": "SEIUSD_PERP.A",
        "TIAUSDT": "TIAUSD_PERP.A",
        "JUPUSDT": "JUPUSD_PERP.A",
        "WLDUSDT": "WLDUSD_PERP.A",
        "PENDLEUSDT": "PENDLEUSD_PERP.A",
        "ORDIUSDT": "ORDIUSD_PERP.A",
        "WUSDT": "WUSD_PERP.A",
        "QNTUSDT": "QNTUSD_PERP.A",
        "ZECUSDT": "ZECUSD_PERP.A",
        "DASHUSDT": "DASHUSD_PERP.A",
        "BATUSDT": "BATUSD_PERP.A",
        "BANDUSDT": "BANDUSD_PERP.A",
        "TONUSDT": "TONUSD_PERP.A",
    }
    
    # Символы которые точно НЕ поддерживаются Coinalyze
    UNSUPPORTED_SYMBOLS = {
        "WUSDT",  # Wormhole - слишком новый
    }

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://api.coinalyze.net/v1",
        request_timeout: float = 15.0,
        max_concurrent_requests: int = 3,  # Макс параллельных запросов
        request_delay: float = 0.35,  # Задержка между запросами (сек)
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            headers={"api_key": self.api_key},
            timeout=request_timeout,
        )
        
        # Rate limiting
        self._semaphore = asyncio.Semaphore(max_concurrent_requests)
        self._request_delay = request_delay
        self._last_request_time = 0.0
        self._lock = asyncio.Lock()

    async def close(self) -> None:
        await self._client.aclose()

    def _convert_symbol(self, symbol: str) -> Optional[str]:
        """
        Конвертирует символ Bybit в формат Coinalyze.
        
        Returns:
            Символ Coinalyze или None если символ не поддерживается
        """
        # Проверяем неподдерживаемые символы
        if symbol in self.UNSUPPORTED_SYMBOLS:
            logging.debug(f"Coinalyze: символ {symbol} не поддерживается")
            return None
        
        # Сначала проверяем прямое соответствие
        if symbol in self.SYMBOL_MAP:
            return self.SYMBOL_MAP[symbol]
        
        # Иначе формируем по шаблону: BTCUSDT -> BTCUSD_PERP.A
        base = symbol.replace("USDT", "").replace("USD", "")
        return f"{base}USD_PERP.A"
    
    def is_symbol_supported(self, symbol: str) -> bool:
        """Проверяет поддерживается ли символ Coinalyze API."""
        return symbol not in self.UNSUPPORTED_SYMBOLS

    async def fetch_metrics(self, symbol: str, exchange: str = "bybit") -> Optional[Dict[str, float]]:
        """
        Возвращает агрегированные метрики по символу:
        - oi_speed: изменение open interest за последние 15 минут
        - oi_value: текущий OI в USD
        - liquidations_15m: объём ликвидаций
        - funding_rate: текущий funding rate
        - long_short_ratio: соотношение лонгов к шортам

        Если API не отвечает/возвращает ошибку, возвращает None.
        """
        coinalyze_symbol = self._convert_symbol(symbol)
        
        # Проверяем что символ поддерживается
        if coinalyze_symbol is None:
            logging.debug(f"Coinalyze: пропускаем неподдерживаемый символ {symbol}")
            return None
        
        metrics: Dict[str, float] = {}
        
        # Получаем текущее время в миллисекундах
        now_ms = int(time.time() * 1000)
        from_ms = now_ms - 20 * 60 * 1000  # 20 минут назад
        
        # 1. Open Interest History
        try:
            oi_data = await self._get(
                "/open-interest-history",
                params={
                    "symbols": coinalyze_symbol,
                    "interval": "5min",
                    "from": from_ms,
                    "to": now_ms,
                },
            )
            
            if oi_data and isinstance(oi_data, list) and len(oi_data) > 0:
                # Coinalyze возвращает [{symbol, history: [[ts, oi], ...]}]
                symbol_data = oi_data[0] if oi_data else {}
                history = symbol_data.get("history", [])
                
                if len(history) >= 2:
                    first_oi = float(history[0][1]) if len(history[0]) > 1 else 0
                    last_oi = float(history[-1][1]) if len(history[-1]) > 1 else 0
                    
                    if first_oi > 0:
                        metrics["oi_speed"] = ((last_oi - first_oi) / first_oi) * 100.0
                    metrics["oi_value"] = last_oi
                    
                    logging.debug(f"Coinalyze OI {symbol}: {first_oi:.0f} -> {last_oi:.0f} ({metrics.get('oi_speed', 0):.2f}%)")
        except Exception as e:
            logging.debug(f"Coinalyze OI failed for {symbol}: {e}")
        
        # 2. Liquidation History
        try:
            liq_data = await self._get(
                "/liquidation-history",
                params={
                    "symbols": coinalyze_symbol,
                    "interval": "5min",
                    "from": from_ms,
                    "to": now_ms,
                },
            )
            
            if liq_data and isinstance(liq_data, list) and len(liq_data) > 0:
                symbol_data = liq_data[0] if liq_data else {}
                history = symbol_data.get("history", [])
                
                # Суммируем ликвидации за последние 15 минут
                total_liq_long = 0.0
                total_liq_short = 0.0
                
                for point in history:
                    # Формат: [ts, liq_buy, liq_sell]
                    if len(point) >= 3:
                        total_liq_long += float(point[1]) if point[1] else 0
                        total_liq_short += float(point[2]) if point[2] else 0
                
                metrics["liquidations_15m"] = total_liq_long + total_liq_short
                metrics["liquidations_long"] = total_liq_long
                metrics["liquidations_short"] = total_liq_short
                
                # Если много ликвидаций лонгов - рынок падает, если шортов - растет
                if total_liq_long + total_liq_short > 0:
                    metrics["liq_ratio"] = total_liq_long / (total_liq_long + total_liq_short)
                    
                logging.debug(f"Coinalyze Liq {symbol}: long={total_liq_long:.0f}, short={total_liq_short:.0f}")
        except Exception as e:
            logging.debug(f"Coinalyze Liq failed for {symbol}: {e}")
        
        # 3. Funding Rate History
        try:
            funding_data = await self._get(
                "/funding-rate-history",
                params={
                    "symbols": coinalyze_symbol,
                    "interval": "1hour",  # Funding обычно каждые 8 часов
                    "from": now_ms - 24 * 60 * 60 * 1000,  # 24 часа
                    "to": now_ms,
                },
            )
            
            if funding_data and isinstance(funding_data, list) and len(funding_data) > 0:
                symbol_data = funding_data[0] if funding_data else {}
                history = symbol_data.get("history", [])
                
                if history:
                    # Берем последний funding rate
                    last_point = history[-1]
                    if len(last_point) >= 2:
                        metrics["funding_rate"] = float(last_point[1]) if last_point[1] else 0
                        
                    # Средний funding за 24 часа
                    if len(history) > 1:
                        avg_funding = sum(float(p[1]) for p in history if len(p) >= 2 and p[1]) / len(history)
                        metrics["avg_funding_24h"] = avg_funding
        except Exception as e:
            logging.debug(f"Coinalyze Funding failed for {symbol}: {e}")
        
        # 4. Long/Short Ratio History
        try:
            ls_data = await self._get(
                "/long-short-ratio-history",
                params={
                    "symbols": coinalyze_symbol,
                    "interval": "5min",
                    "from": from_ms,
                    "to": now_ms,
                },
            )
            
            if ls_data and isinstance(ls_data, list) and len(ls_data) > 0:
                symbol_data = ls_data[0] if ls_data else {}
                history = symbol_data.get("history", [])
                
                if history:
                    last_point = history[-1]
                    if len(last_point) >= 2:
                        metrics["long_short_ratio"] = float(last_point[1]) if last_point[1] else 1.0
        except Exception as e:
            logging.debug(f"Coinalyze L/S Ratio failed for {symbol}: {e}")

        if metrics:
            logging.info(f"📊 Coinalyze {symbol}: OI={metrics.get('oi_speed', 'N/A'):.2f}%, Liq={metrics.get('liquidations_15m', 0):.0f}, Funding={metrics.get('funding_rate', 'N/A')}")
        
        return metrics if metrics else None

    async def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        """
        Выполняет GET запрос к Coinalyze API с rate limiting.
        
        Rate Limiting:
        - Семафор ограничивает до max_concurrent_requests параллельных запросов
        - Throttle добавляет минимальную задержку между запросами
        """
        async with self._semaphore:
            # Throttle: обеспечиваем минимальную задержку между запросами
            async with self._lock:
                now = time.time()
                elapsed = now - self._last_request_time
                if elapsed < self._request_delay:
                    await asyncio.sleep(self._request_delay - elapsed)
                self._last_request_time = time.time()
            
            try:
                resp = await self._client.get(path, params=params)
                
                # Логируем для отладки
                if resp.status_code != 200:
                    logging.warning(f"Coinalyze API {path}: status={resp.status_code}, response={resp.text[:200]}")
                
                resp.raise_for_status()
                data = resp.json()
                
                # Проверяем на ошибку в ответе
                if isinstance(data, dict):
                    if "error" in data:
                        logging.warning(f"Coinalyze API error: {data.get('error')}")
                        return None
                    # Некоторые эндпоинты оборачивают результат в поле "data"
                    if "data" in data:
                        return data["data"]
                
                return data
                
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 401:
                    logging.error("Coinalyze: Недействительный API ключ! Проверьте COINALYZE_API_KEY в .env")
                elif e.response.status_code == 403:
                    logging.error("Coinalyze: Доступ запрещён. Возможно нужно обновить API ключ или план подписки.")
                elif e.response.status_code == 429:
                    logging.warning("Coinalyze: Превышен лимит запросов. Подождите немного.")
                    # Не бросаем исключение для 429 — просто возвращаем None
                    return None
                raise
            except Exception as e:
                logging.debug(f"Coinalyze request failed: {e}")
                raise
    
    async def test_connection(self) -> bool:
        """
        Проверяет работоспособность API ключа.
        Возвращает True если соединение успешно.
        """
        try:
            # Простой запрос для проверки
            import time
            now_ms = int(time.time() * 1000)
            result = await self._get(
                "/open-interest-history",
                params={
                    "symbols": "BTCUSD_PERP.A",
                    "interval": "1hour",
                    "from": now_ms - 3600000,
                    "to": now_ms,
                }
            )
            if result:
                logging.info("✅ Coinalyze API: соединение успешно!")
                return True
            return False
        except Exception as e:
            logging.error(f"❌ Coinalyze API: ошибка соединения - {e}")
            return False


