from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import httpx


BYBIT_BASE_URL = "https://api.bybit.com"


@dataclass
class BybitInstrument:
    symbol: str
    last_price: float
    change_pct_24h: float
    turnover_24h: float
    volume_24h: float
    funding_rate: Optional[float] = None
    open_interest: Optional[float] = None


class BybitDataClient:
    """
    Лёгкий HTTP-клиент для получения производных данных с Bybit.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        api_secret: Optional[str] = None,
        *,
        base_url: str = BYBIT_BASE_URL,
        request_timeout: float = 10.0,
        category: str = "linear",
        max_concurrent_requests: int = 8,
        max_retries: int = 3,
        retry_backoff_sec: float = 0.6,
        trust_env: bool = False,
    ) -> None:
        self.api_key = api_key
        self.api_secret = api_secret
        self.base_url = base_url.rstrip("/")
        self.request_timeout = request_timeout
        self.category = category
        self._client: Optional[httpx.AsyncClient] = None
        self._lock = asyncio.Lock()
        # Rate limiting / resiliency: helps avoid bursts that lead to missing TF data.
        self._semaphore = asyncio.Semaphore(max(1, int(max_concurrent_requests)))
        self._max_retries = max(0, int(max_retries))
        self._retry_backoff_sec = float(retry_backoff_sec)
        # IMPORTANT: when HTTP(S)_PROXY is set (e.g. for OpenAI), httpx will route ALL traffic via proxy.
        # This often breaks Bybit connectivity. Default to trust_env=False to bypass system proxy for Bybit.
        self._trust_env = bool(trust_env)
        self._instrument_cache: Dict[str, Tuple[float, float]] = {}  # symbol -> (max_leverage, ts_epoch_sec)

    async def _get_client(self) -> httpx.AsyncClient:
        async with self._lock:
            if self._client is None:
                headers = {}
                # Для публичных эндпоинтов ключ не требуется, но оставим хук
                if self.api_key:
                    headers["X-BAPI-API-KEY"] = self.api_key
                self._client = httpx.AsyncClient(
                    base_url=self.base_url,
                    timeout=self.request_timeout,
                    headers=headers,
                    trust_env=self._trust_env,
                )
            return self._client

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    async def _request(self, method: str, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        Выполняет запрос к Bybit с ограничением параллельности и ретраями.
        Это снижает шанс "дыр" в данных (MTF insufficient) при массовых параллельных запросах.
        """
        async with self._semaphore:
            client = await self._get_client()
            last_exc: Exception | None = None
            attempts = 1 + self._max_retries
            for i in range(attempts):
                try:
                    resp = await client.request(method, path, params=params)
                    resp.raise_for_status()
                    data = resp.json()
                    if data.get("retCode") != 0:
                        raise RuntimeError(f"Bybit API error: {data.get('retMsg')} ({data.get('retCode')})")
                    return data.get("result") or {}
                except Exception as exc:
                    last_exc = exc
                    if i >= attempts - 1:
                        break
                    # Exponential backoff with small cap.
                    delay = min(8.0, self._retry_backoff_sec * (2 ** i))
                    await asyncio.sleep(delay)
            assert last_exc is not None
            raise last_exc

    async def fetch_ohlcv(self, symbol: str, interval: str, limit: int = 200) -> List[Dict[str, Any]]:
        """
        Получает историю свечей. interval: '1m','15m','1h','4h','1d'
        """
        params = {
            "category": self.category,
            "symbol": symbol,
            "interval": self._map_interval(interval),
            "limit": min(limit, 1000),
        }
        data = await self._request("GET", "/v5/market/kline", params)
        rows = data.get("list") or []
        candles: List[Dict[str, Any]] = []
        for row in rows:
            # row = [start, open, high, low, close, volume, turnover]
            candles.append(
                {
                    "ts": int(row[0]),
                    "open": float(row[1]),
                    "high": float(row[2]),
                    "low": float(row[3]),
                    "close": float(row[4]),
                    "volume": float(row[5]),
                    "turnover": float(row[6]),
                }
            )
        candles.sort(key=lambda x: x["ts"])
        return candles

    async def fetch_open_interest(self, symbol: str, interval: str = "5min", limit: int = 50) -> List[Dict[str, Any]]:
        # Bybit open-interest API требует interval в формате "5", "15", "30", "60", "240", "D"
        # Но судя по ошибкам, возможно нужен другой endpoint или формат
        # Используем endpoint без interval для получения текущего OI
        params = {
            "category": self.category,
            "symbol": symbol,
        }
        try:
            # Пробуем сначала без interval (текущий OI)
            data = await self._request("GET", "/v5/market/open-interest", params)
            rows = data.get("list") or []
            if rows:
                ois: List[Dict[str, Any]] = []
                for row in rows:
                    ois.append({"ts": int(row["timestamp"]), "value": float(row["openInterest"])})
                ois.sort(key=lambda x: x["ts"])
                return ois
            
            # Если нет данных, пробуем с interval
            interval_map = {
                "5min": "5",
                "15min": "15",
                "30min": "30",
                "1h": "60",
                "4h": "240",
                "1d": "D",
            }
            interval_value = interval_map.get(interval, "5")
            params["interval"] = interval_value
            params["limit"] = min(limit, 200)
            data = await self._request("GET", "/v5/market/open-interest", params)
            rows = data.get("list") or []
            ois: List[Dict[str, Any]] = []
            for row in rows:
                ois.append({"ts": int(row["timestamp"]), "value": float(row["openInterest"])})
            ois.sort(key=lambda x: x["ts"])
            return ois
        except Exception as e:
            logging.debug(f"Bybit: failed to fetch open interest for {symbol}: {e}")
            return []

    async def fetch_funding_rate(self, symbol: str, limit: int = 5) -> List[Dict[str, Any]]:
        # Сначала получаем текущий funding rate
        params_current = {
            "category": self.category,
            "symbol": symbol,
        }
        try:
            data_current = await self._request("GET", "/v5/market/tickers", params_current)
            tickers = data_current.get("list") or []
            current_rate = None
            for ticker in tickers:
                if ticker.get("symbol") == symbol:
                    current_rate = float(ticker.get("fundingRate") or 0.0)
                    break
            
            if current_rate is not None:
                return [{
                    "ts": int(datetime.now().timestamp() * 1000),
                    "rate": current_rate,
                    "index_price": 0.0,
                }]
        except Exception:
            pass
        
        # Fallback на историю (если нужна)
        params = {
            "symbol": symbol,
            "category": self.category,
            "limit": min(limit, 200),
        }
        try:
            data = await self._request("GET", "/v5/market/funding/history", params)
            rows = data.get("list") or []
            result = []
            for row in rows:
                result.append(
                    {
                        "ts": int(row["fundingRateTimestamp"]),
                        "rate": float(row["fundingRate"]),
                        "index_price": float(row.get("indexPrice") or 0.0),
                    }
                )
            result.sort(key=lambda x: x["ts"])
            return result
        except Exception:
            return []

    async def fetch_funding_history(self, symbol: str, limit: int = 20) -> List[Dict[str, Any]]:
        """
        История funding rate (для расчёта ΔFunding).
        Возвращает отсортированный по времени список точек: [{"ts":..., "rate":...}, ...]
        """
        params = {
            "symbol": symbol,
            "category": self.category,
            "limit": min(limit, 200),
        }
        try:
            data = await self._request("GET", "/v5/market/funding/history", params)
            rows = data.get("list") or []
            result: List[Dict[str, Any]] = []
            for row in rows:
                result.append(
                    {
                        "ts": int(row["fundingRateTimestamp"]),
                        "rate": float(row["fundingRate"]),
                        "index_price": float(row.get("indexPrice") or 0.0),
                    }
                )
            result.sort(key=lambda x: x["ts"])
            return result
        except Exception:
            return []

    async def fetch_max_leverage(self, symbol: str, cache_ttl_sec: int = 3600) -> Optional[float]:
        """
        Возвращает максимальное плечо для конкретного инструмента (Bybit v5 /market/instruments-info).
        Нужен для соблюдения правила leverage 20–50 с учётом ограничений символа.
        """
        now = datetime.now().timestamp()
        cached = self._instrument_cache.get(symbol)
        if cached and (now - cached[1]) < cache_ttl_sec:
            return cached[0]

        params = {"category": self.category, "symbol": symbol}
        try:
            data = await self._request("GET", "/v5/market/instruments-info", params)
            rows = data.get("list") or []
            if not rows:
                return None
            row = rows[0]
            lev_filter = row.get("leverageFilter") or {}
            max_lev = lev_filter.get("maxLeverage")
            if max_lev is None:
                return None
            max_lev_f = float(max_lev)
            self._instrument_cache[symbol] = (max_lev_f, now)
            return max_lev_f
        except Exception as e:
            logging.debug(f"Bybit: failed to fetch max leverage for {symbol}: {e}")
            return None

    async def fetch_long_short_ratio(self, symbol: str, period: str = "5min", limit: int = 50) -> List[Dict[str, Any]]:
        # Bybit требует interval вместо period для account-ratio
        # Маппинг period -> interval
        period_to_interval = {
            "5min": "5",
            "15min": "15",
            "30min": "30",
            "1h": "60",
            "4h": "240",
            "1d": "D",
        }
        interval = period_to_interval.get(period, "5")
        
        params = {
            "category": self.category,
            "symbol": symbol,
            "interval": interval,
            "limit": min(limit, 200),
        }
        try:
            data = await self._request("GET", "/v5/market/account-ratio", params)
            rows = data.get("list") or []
            ratios = []
            for row in rows:
                ratio_value = 0.0
                if "longShortRatio" in row:
                    ratio_value = float(row.get("longShortRatio") or 0.0)
                elif isinstance(row.get("longAccount"), dict):
                    ratio_value = float(row["longAccount"].get("accountsRatio") or 0.0)
                ratios.append(
                    {
                        "ts": int(row.get("timestamp") or row.get("time") or 0),
                        "long_short_ratio": ratio_value,
                        "buy_ratio": float(row.get("buyRatio") or 0.0),
                        "sell_ratio": float(row.get("sellRatio") or 0.0),
                    }
                )
            ratios.sort(key=lambda x: x["ts"])
            return ratios
        except Exception:
            return []

    async def fetch_orderbook(self, symbol: str, depth: int = 50) -> Dict[str, List[Dict[str, float]]]:
        params = {
            "category": self.category,
            "symbol": symbol,
            "limit": min(depth, 200),
        }
        data = await self._request("GET", "/v5/market/orderbook", params)
        return {
            "bids": [{"price": float(p[0]), "size": float(p[1])} for p in data.get("b") or []],
            "asks": [{"price": float(p[0]), "size": float(p[1])} for p in data.get("a") or []],
        }

    async def fetch_top_instruments(self, max_pairs: int = 20, min_volume_usdt: float = 5_000_000) -> List[BybitInstrument]:
        params = {"category": self.category}
        data = await self._request("GET", "/v5/market/tickers", params)
        tickers = data.get("list") or []
        instruments: List[BybitInstrument] = []
        for row in tickers:
            try:
                turnover = float(row.get("turnover24h") or 0.0)
                volume = float(row.get("volume24h") or 0.0)
                if turnover < min_volume_usdt:
                    continue
                instruments.append(
                    BybitInstrument(
                        symbol=row["symbol"],
                        last_price=float(row.get("lastPrice") or 0.0),
                        change_pct_24h=float(row.get("price24hPcnt") or 0.0) * 100,
                        turnover_24h=turnover,
                        volume_24h=volume,
                        funding_rate=float(row.get("fundingRate") or 0.0) if row.get("fundingRate") is not None else None,
                        open_interest=float(row.get("openInterest") or 0.0) if row.get("openInterest") is not None else None,
                    )
                )
            except Exception as exc:
                logging.debug("Failed to parse ticker row %s: %s", row, exc)
                continue
        instruments.sort(key=lambda x: x.turnover_24h, reverse=True)
        return instruments[:max_pairs]

    async def fetch_last_price(self, symbol: str) -> Optional[float]:
        """Последняя цена (mark/last) через /v5/market/tickers."""
        params = {"category": self.category, "symbol": symbol}
        try:
            data = await self._request("GET", "/v5/market/tickers", params)
            tickers = data.get("list") or []
            for t in tickers:
                if t.get("symbol") == symbol:
                    return float(t.get("lastPrice") or 0.0)
        except Exception:
            return None
        return None

    @staticmethod
    def _map_interval(interval: str) -> str:
        interval = interval.lower()
        mapping = {
            "1m": "1",
            "3m": "3",
            "5m": "5",
            "15m": "15",
            "30m": "30",
            "1h": "60",
            "2h": "120",
            "4h": "240",
            "6h": "360",
            "12h": "720",
            "1d": "D",
            "1w": "W",
        }
        if interval not in mapping:
            logging.warning("Unsupported interval %s, fallback to 60", interval)
        return mapping.get(interval, "60")


