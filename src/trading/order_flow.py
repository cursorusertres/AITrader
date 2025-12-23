"""
Order Flow Analysis — анализ потока ордеров.

Ключевые метрики:
- Market Delta: разница покупок и продаж по рынку
- CVD (Cumulative Volume Delta): накопленная дельта
- Order Book Imbalance: дисбаланс в стакане bid/ask
- Volume Anomaly: аномальный объём относительно истории
- Aggressor Ratio: соотношение агрессивных покупок к продажам

Это то, что РЕАЛЬНО двигает цену — спрос и предложение.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import List, Dict, Optional, Tuple
from datetime import datetime, timezone

import httpx


@dataclass
class OrderFlowMetrics:
    """Метрики потока ордеров."""
    symbol: str
    timestamp: datetime
    
    # Market Delta (покупки - продажи за период)
    delta_1m: float = 0.0      # За 1 минуту
    delta_5m: float = 0.0      # За 5 минут
    delta_15m: float = 0.0     # За 15 минут
    
    # CVD — накопленная дельта
    cvd: float = 0.0
    cvd_trend: str = "neutral"  # "buying", "selling", "neutral"
    
    # Order Book Imbalance
    bid_volume: float = 0.0    # Сумма bid в стакане
    ask_volume: float = 0.0    # Сумма ask в стакане
    book_imbalance: float = 0.0  # (bid - ask) / (bid + ask)
    imbalance_signal: str = "neutral"  # "buyers_stronger", "sellers_stronger", "neutral"
    
    # Volume Anomaly
    volume_ratio: float = 1.0  # Текущий объём / средний
    is_anomaly: bool = False   # > 3x от среднего
    is_super_anomaly: bool = False  # > 10x от среднего
    
    # Aggressor Analysis
    buy_volume: float = 0.0    # Объём покупок по рынку
    sell_volume: float = 0.0   # Объём продаж по рынку
    aggressor_ratio: float = 1.0  # buy_volume / sell_volume
    
    # Сигнал дисбаланса
    imbalance_score: float = 0.0  # -100 to +100 (отрицательный = продажи, положительный = покупки)
    signal: str = "neutral"  # "strong_buy", "buy", "neutral", "sell", "strong_sell"
    
    # Флаг низкой ликвидности
    is_low_liquidity: bool = False


class OrderFlowAnalyzer:
    """
    Анализатор потока ордеров.
    
    Собирает данные напрямую с биржи:
    - Recent trades для расчёта дельты
    - Order book для анализа стакана
    - Tickers для объёмов
    """
    
    def __init__(self, base_url: str = "https://api.bybit.com"):
        self.base_url = base_url
        self._client: Optional[httpx.AsyncClient] = None
    
    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(base_url=self.base_url, timeout=10.0)
        return self._client
    
    async def close(self):
        if self._client:
            await self._client.aclose()
            self._client = None
    
    async def analyze(self, symbol: str, avg_daily_volume: float = 0) -> Optional[OrderFlowMetrics]:
        """
        Полный анализ Order Flow для символа.
        
        Args:
            symbol: Торговая пара (например BTCUSDT)
            avg_daily_volume: Средний дневной объём для расчёта аномалий
        """
        try:
            # Параллельно запрашиваем все данные
            trades_task = self._fetch_recent_trades(symbol, limit=1000)
            orderbook_task = self._fetch_orderbook(symbol, limit=50)
            
            import asyncio
            trades, orderbook = await asyncio.gather(trades_task, orderbook_task)
            
            if not trades:
                logging.warning(f"OrderFlow: нет данных trades для {symbol}")
                return None
            
            # 1. Анализ trades — Market Delta
            delta_metrics = self._calculate_delta(trades)
            
            # 2. Анализ стакана — Order Book Imbalance
            book_metrics = self._calculate_book_imbalance(orderbook) if orderbook else {}
            
            # 3. Volume Anomaly
            volume_metrics = self._calculate_volume_anomaly(trades, avg_daily_volume)
            
            # 4. Итоговый сигнал дисбаланса
            imbalance_score, signal = self._calculate_imbalance_signal(
                delta_metrics, book_metrics, volume_metrics
            )
            
            return OrderFlowMetrics(
                symbol=symbol,
                timestamp=datetime.now(timezone.utc),
                
                # Delta
                delta_1m=delta_metrics.get("delta_1m", 0),
                delta_5m=delta_metrics.get("delta_5m", 0),
                delta_15m=delta_metrics.get("delta_15m", 0),
                cvd=delta_metrics.get("cvd", 0),
                cvd_trend=delta_metrics.get("cvd_trend", "neutral"),
                
                # Order Book
                bid_volume=book_metrics.get("bid_volume", 0),
                ask_volume=book_metrics.get("ask_volume", 0),
                book_imbalance=book_metrics.get("imbalance", 0),
                imbalance_signal=book_metrics.get("signal", "neutral"),
                
                # Volume
                volume_ratio=volume_metrics.get("ratio", 1),
                is_anomaly=volume_metrics.get("is_anomaly", False),
                is_super_anomaly=volume_metrics.get("is_super_anomaly", False),
                
                # Aggressor
                buy_volume=delta_metrics.get("buy_volume", 0),
                sell_volume=delta_metrics.get("sell_volume", 0),
                aggressor_ratio=delta_metrics.get("aggressor_ratio", 1),
                
                # Signal
                imbalance_score=imbalance_score,
                signal=signal
            )
            
        except Exception as e:
            logging.error(f"OrderFlow: ошибка анализа {symbol}: {e}")
            return None
    
    async def _fetch_recent_trades(self, symbol: str, limit: int = 1000) -> List[Dict]:
        """Получает последние сделки."""
        try:
            client = await self._get_client()
            resp = await client.get(
                "/v5/market/recent-trade",
                params={"category": "linear", "symbol": symbol, "limit": limit}
            )
            data = resp.json()
            if data.get("retCode") == 0:
                return data.get("result", {}).get("list", [])
        except Exception as e:
            logging.warning(f"OrderFlow: ошибка получения trades {symbol}: {e}")
        return []
    
    async def _fetch_orderbook(self, symbol: str, limit: int = 50) -> Dict:
        """Получает стакан заявок."""
        try:
            client = await self._get_client()
            resp = await client.get(
                "/v5/market/orderbook",
                params={"category": "linear", "symbol": symbol, "limit": limit}
            )
            data = resp.json()
            if data.get("retCode") == 0:
                return data.get("result", {})
        except Exception as e:
            logging.warning(f"OrderFlow: ошибка получения orderbook {symbol}: {e}")
        return {}
    
    def _calculate_delta(self, trades: List[Dict]) -> Dict:
        """
        Рассчитывает Market Delta по сделкам.
        
        Bybit trades format:
        - side: "Buy" или "Sell" (направление taker'а)
        - size: объём
        - time: timestamp
        """
        if not trades:
            return {}
        
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        
        # Агрегируем по времени
        delta_1m = 0.0
        delta_5m = 0.0
        delta_15m = 0.0
        buy_volume = 0.0
        sell_volume = 0.0
        
        for trade in trades:
            try:
                size = float(trade.get("size", 0))
                side = trade.get("side", "")
                time_ms = int(trade.get("time", 0))
                
                age_ms = now_ms - time_ms
                age_min = age_ms / 60000
                
                # Направление: Buy = покупка по рынку (taker купил)
                if side == "Buy":
                    buy_volume += size
                    if age_min <= 1:
                        delta_1m += size
                    if age_min <= 5:
                        delta_5m += size
                    if age_min <= 15:
                        delta_15m += size
                else:
                    sell_volume += size
                    if age_min <= 1:
                        delta_1m -= size
                    if age_min <= 5:
                        delta_5m -= size
                    if age_min <= 15:
                        delta_15m -= size
                        
            except (ValueError, TypeError):
                continue
        
        # CVD и тренд
        cvd = buy_volume - sell_volume
        if cvd > buy_volume * 0.1:
            cvd_trend = "buying"
        elif cvd < -sell_volume * 0.1:
            cvd_trend = "selling"
        else:
            cvd_trend = "neutral"
        
        # Aggressor ratio
        aggressor_ratio = buy_volume / sell_volume if sell_volume > 0 else 1.0
        
        return {
            "delta_1m": delta_1m,
            "delta_5m": delta_5m,
            "delta_15m": delta_15m,
            "cvd": cvd,
            "cvd_trend": cvd_trend,
            "buy_volume": buy_volume,
            "sell_volume": sell_volume,
            "aggressor_ratio": aggressor_ratio,
        }
    
    def _calculate_book_imbalance(self, orderbook: Dict) -> Dict:
        """
        Рассчитывает дисбаланс в стакане.
        
        Imbalance = (bid_vol - ask_vol) / (bid_vol + ask_vol)
        Положительный = больше покупателей
        """
        bids = orderbook.get("b", [])  # [[price, size], ...]
        asks = orderbook.get("a", [])
        
        bid_volume = sum(float(b[1]) for b in bids) if bids else 0
        ask_volume = sum(float(a[1]) for a in asks) if asks else 0
        
        total = bid_volume + ask_volume
        if total == 0:
            return {"bid_volume": 0, "ask_volume": 0, "imbalance": 0, "signal": "neutral"}
        
        imbalance = (bid_volume - ask_volume) / total
        
        if imbalance > 0.2:
            signal = "buyers_stronger"
        elif imbalance < -0.2:
            signal = "sellers_stronger"
        else:
            signal = "neutral"
        
        return {
            "bid_volume": bid_volume,
            "ask_volume": ask_volume,
            "imbalance": imbalance,
            "signal": signal,
        }
    
    def _calculate_volume_anomaly(self, trades: List[Dict], avg_daily_volume: float) -> Dict:
        """
        Ищет аномальные объёмы.
        
        Аномалия: текущий объём > 3x от среднего
        Супер-аномалия: > 10x
        """
        if not trades:
            return {"ratio": 1, "is_anomaly": False, "is_super_anomaly": False}
        
        # Считаем объём за последние 15 минут
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        recent_volume = 0.0
        
        for trade in trades:
            try:
                time_ms = int(trade.get("time", 0))
                if now_ms - time_ms <= 15 * 60 * 1000:  # 15 минут
                    recent_volume += float(trade.get("size", 0))
            except:
                continue
        
        # Если нет среднего, используем эвристику
        if avg_daily_volume <= 0:
            avg_daily_volume = recent_volume * 96  # Экстраполяция на 24 часа
        
        # Ожидаемый объём за 15 минут = дневной / 96
        expected_15m = avg_daily_volume / 96
        
        ratio = recent_volume / expected_15m if expected_15m > 0 else 1.0
        
        return {
            "ratio": ratio,
            "recent_volume": recent_volume,
            "expected_volume": expected_15m,
            "is_anomaly": ratio > 3.0,
            "is_super_anomaly": ratio > 10.0,
        }
    
    def _calculate_imbalance_signal(
        self, 
        delta: Dict, 
        book: Dict, 
        volume: Dict
    ) -> Tuple[float, str]:
        """
        Рассчитывает итоговый сигнал дисбаланса.
        
        Комбинирует:
        - Market Delta (вес 40%)
        - Order Book Imbalance (вес 30%)
        - Volume Anomaly (вес 30%)
        
        Returns:
            (score: -100 to +100, signal: str)
        """
        score = 0.0
        
        # 1. Delta score (-50 to +50)
        aggressor_ratio = delta.get("aggressor_ratio", 1.0)
        if aggressor_ratio > 1:
            delta_score = min(50, (aggressor_ratio - 1) * 25)  # Покупки
        else:
            delta_score = max(-50, (aggressor_ratio - 1) * 25)  # Продажи
        score += delta_score * 0.4
        
        # 2. Book imbalance score (-30 to +30)
        book_imbalance = book.get("imbalance", 0)
        book_score = book_imbalance * 100  # -100 to +100
        score += book_score * 0.3
        
        # 3. Volume anomaly boost (усиливает сигнал)
        volume_ratio = volume.get("ratio", 1.0)
        if volume.get("is_super_anomaly"):
            score *= 2.0  # Супер-аномалия удваивает сигнал
        elif volume.get("is_anomaly"):
            score *= 1.5  # Аномалия усиливает на 50%
        
        # Clamp to -100 to +100
        score = max(-100, min(100, score))
        
        # Determine signal
        if score > 50:
            signal = "strong_buy"
        elif score > 20:
            signal = "buy"
        elif score < -50:
            signal = "strong_sell"
        elif score < -20:
            signal = "sell"
        else:
            signal = "neutral"
        
        return score, signal


async def scan_for_imbalances(
    symbols: List[str],
    min_score: float = 30.0
) -> List[OrderFlowMetrics]:
    """
    Сканирует список символов на дисбалансы.
    
    Возвращает только те, где |imbalance_score| > min_score.
    """
    analyzer = OrderFlowAnalyzer()
    results = []
    
    try:
        import asyncio
        tasks = [analyzer.analyze(s) for s in symbols]
        all_metrics = await asyncio.gather(*tasks, return_exceptions=True)
        
        for metrics in all_metrics:
            if isinstance(metrics, OrderFlowMetrics):
                if abs(metrics.imbalance_score) >= min_score:
                    results.append(metrics)
                    logging.info(
                        f"🔥 IMBALANCE: {metrics.symbol} | "
                        f"score={metrics.imbalance_score:+.1f} | "
                        f"signal={metrics.signal} | "
                        f"delta_5m={metrics.delta_5m:+.2f} | "
                        f"book={metrics.book_imbalance:+.2f}"
                    )
    finally:
        await analyzer.close()
    
    # Сортируем по силе дисбаланса
    results.sort(key=lambda x: abs(x.imbalance_score), reverse=True)
    return results

