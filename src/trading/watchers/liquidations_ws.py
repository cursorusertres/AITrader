from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set


BYBIT_PUBLIC_WS_LINEAR = "wss://stream.bybit.com/v5/public/linear"


@dataclass
class WindowAgg:
    total_notional: float = 0.0
    count: int = 0
    long_liq_notional: float = 0.0   # ликвидации лонгов (обычно side=Sell)
    short_liq_notional: float = 0.0  # ликвидации шортов (обычно side=Buy)

    @property
    def imbalance(self) -> float:
        """Directional imbalance: (-1..+1), >0 доминируют short liq (вверх), <0 доминируют long liq (вниз)."""
        denom = self.long_liq_notional + self.short_liq_notional
        if denom <= 0:
            return 0.0
        return (self.short_liq_notional - self.long_liq_notional) / denom


class LiquidationsAggregator:
    """
    Агрегирует поток ликвидаций в минутные бакеты и считает окна 1m/5m/15m.
    Хранение: на символ держим последние ~20 минут.
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        # symbol -> minute_ts (epoch minutes) -> WindowAgg
        self._buckets: Dict[str, Dict[int, WindowAgg]] = {}

    async def add_event(self, *, symbol: str, ts_ms: int, side: str, price: float, qty: float) -> None:
        minute = int(ts_ms // 60000)
        notional = float(price) * float(qty)
        side_norm = (side or "").lower()
        async with self._lock:
            per_sym = self._buckets.setdefault(symbol, {})
            agg = per_sym.get(minute)
            if agg is None:
                agg = WindowAgg()
                per_sym[minute] = agg
            agg.total_notional += notional
            agg.count += 1
            # Bybit liquidation stream: Buy обычно означает short liquidations, Sell — long liquidations.
            if side_norm == "buy":
                agg.short_liq_notional += notional
            elif side_norm == "sell":
                agg.long_liq_notional += notional

            # cleanup: оставляем последние 20 минут
            cutoff = int(time.time() // 60) - 20
            for m in list(per_sym.keys()):
                if m < cutoff:
                    per_sym.pop(m, None)

    async def get_windows(self, symbol: str, now_ts_ms: Optional[int] = None) -> Dict[str, WindowAgg]:
        now_ms = int(now_ts_ms or (time.time() * 1000))
        now_min = int(now_ms // 60000)
        async with self._lock:
            per_sym = self._buckets.get(symbol, {})

            def sum_last(n_min: int) -> WindowAgg:
                out = WindowAgg()
                for m in range(now_min - (n_min - 1), now_min + 1):
                    a = per_sym.get(m)
                    if not a:
                        continue
                    out.total_notional += a.total_notional
                    out.count += a.count
                    out.long_liq_notional += a.long_liq_notional
                    out.short_liq_notional += a.short_liq_notional
                return out

            return {"1m": sum_last(1), "5m": sum_last(5), "15m": sum_last(15)}


class BybitLiquidationsWS:
    """
    Public WS v5 для ликвидаций (linear).
    - Поддерживает подписку на набор символов.
    - Держит агрегацию 1m/5m/15m.
    - Авто-reconnect.
    """

    def __init__(self, url: str = BYBIT_PUBLIC_WS_LINEAR) -> None:
        self.url = url
        self.agg = LiquidationsAggregator()
        self._symbols: Set[str] = set()
        self._task: Optional[asyncio.Task] = None
        self._stop = asyncio.Event()
        self._connected = asyncio.Event()
        self._ws = None
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._task = None
        self._connected.clear()

    def is_connected(self) -> bool:
        return self._connected.is_set()

    async def set_symbols(self, symbols: List[str]) -> None:
        """Обновляет набор символов для подписки. Делает resubscribe при активном соединении."""
        new = {s for s in symbols if s}
        async with self._lock:
            if new == self._symbols:
                return
            self._symbols = new
            ws = self._ws
        if ws is not None:
            await self._send_subscribe(ws, sorted(self._symbols))

    async def get_metrics(self, symbol: str) -> Optional[Dict[str, Dict[str, float]]]:
        if not self.is_connected():
            return None
        windows = await self.agg.get_windows(symbol)
        out: Dict[str, Dict[str, float]] = {}
        for w, a in windows.items():
            out[w] = {
                "total_notional": float(a.total_notional),
                "count": int(a.count),
                "long_liq_notional": float(a.long_liq_notional),
                "short_liq_notional": float(a.short_liq_notional),
                "imbalance": float(a.imbalance),
            }
        return out

    async def _run_loop(self) -> None:
        # websockets — опциональная зависимость: если не установлена, graceful fallback (WS выключен).
        try:
            import websockets  # type: ignore
        except Exception as e:
            logging.warning("LiquidationsWS: websockets not available (%s). Falling back (WS disabled).", e)
            # не выходим из процесса, просто "усыпляем" таску
            while not self._stop.is_set():
                await asyncio.sleep(60.0)
            return

        backoff = 1.0
        while not self._stop.is_set():
            try:
                async with websockets.connect(self.url, ping_interval=20, ping_timeout=20, close_timeout=10) as ws:
                    async with self._lock:
                        self._ws = ws
                    self._connected.set()
                    backoff = 1.0
                    async with self._lock:
                        syms = sorted(self._symbols)
                    if syms:
                        await self._send_subscribe(ws, syms)
                    logging.info("LiquidationsWS: connected (%s), symbols=%d", self.url, len(syms))
                    await self._read_messages(ws)
            except asyncio.CancelledError:
                break
            except Exception as e:
                self._connected.clear()
                async with self._lock:
                    self._ws = None
                logging.warning("LiquidationsWS: connection error: %s", e)
                await asyncio.sleep(min(30.0, backoff))
                backoff *= 1.7

        self._connected.clear()
        async with self._lock:
            self._ws = None

    async def _send_subscribe(self, ws, symbols: List[str]) -> None:
        args = [f"liquidation.{s}" for s in symbols]
        if not args:
            return
        msg = {"op": "subscribe", "args": args}
        try:
            await ws.send(json.dumps(msg))
        except Exception as e:
            logging.debug("LiquidationsWS: subscribe send failed: %s", e)

    async def _read_messages(self, ws) -> None:
        async for raw in ws:
            if self._stop.is_set():
                return
            try:
                data = json.loads(raw)
            except Exception:
                continue
            topic = data.get("topic", "")
            if not topic or "liquidation" not in topic:
                continue
            payload = data.get("data")
            if payload is None:
                continue
            symbol = topic.split(".", 1)[1] if "." in topic else ""

            items: List[Dict[str, Any]]
            if isinstance(payload, list):
                items = payload
            elif isinstance(payload, dict):
                items = [payload]
            else:
                continue

            for it in items:
                try:
                    ts_ms = int(it.get("time") or it.get("ts") or it.get("T") or (time.time() * 1000))
                    side = str(it.get("side") or it.get("S") or "")
                    price = float(it.get("price") or it.get("p") or 0.0)
                    qty = float(it.get("size") or it.get("qty") or it.get("v") or 0.0)
                    if price <= 0 or qty <= 0:
                        continue
                    await self.agg.add_event(symbol=symbol, ts_ms=ts_ms, side=side, price=price, qty=qty)
                except Exception:
                    continue


