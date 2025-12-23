from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Optional

from src.trading.data_clients.bybit import BybitDataClient
from src.trading.journal.trade_journal import TradeJournal, TradeRecord


@dataclass
class TrackerConfig:
    poll_interval_sec: int = 60
    fail_pnl_leveraged_pct: float = -150.0
    close_on_tp1: bool = True


def _signed_price_move_pct(direction: str, entry: float, price: float) -> float:
    if entry <= 0:
        return 0.0
    move = ((price - entry) / entry) * 100.0
    if "Short" in direction:
        return -move
    return move


def _mae_mfe(direction: str, entry: float, min_seen: float, max_seen: float) -> tuple[float, float]:
    if entry <= 0:
        return 0.0, 0.0
    # Price % (not leveraged)
    if "Short" in direction:
        mfe = ((entry - min_seen) / entry) * 100.0  # favorable: price down
        mae = ((max_seen - entry) / entry) * 100.0  # adverse: price up
    else:
        mfe = ((max_seen - entry) / entry) * 100.0  # favorable: price up
        mae = ((entry - min_seen) / entry) * 100.0  # adverse: price down
    return max(0.0, mae), max(0.0, mfe)


class TradeTracker:
    def __init__(self, bybit: BybitDataClient, journal: TradeJournal, cfg: Optional[TrackerConfig] = None) -> None:
        self.bybit = bybit
        self.journal = journal
        self.cfg = cfg or TrackerConfig()
        self._task: Optional[asyncio.Task] = None
        self._stop = asyncio.Event()

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(2)
        while not self._stop.is_set():
            try:
                await self.update_once()
            except Exception as e:
                logging.debug("TradeTracker: update_once failed: %s", e)
            await asyncio.sleep(max(10, int(self.cfg.poll_interval_sec)))

    async def update_once(self) -> None:
        open_trades = self.journal.iter_open_trades()
        if not open_trades:
            return
        # group by symbol is possible, but counts are small, keep simple
        for tr in open_trades:
            await self._update_trade(tr)

    async def _update_trade(self, tr: TradeRecord) -> None:
        price = await self.bybit.fetch_last_price(tr.symbol)
        if price is None or price <= 0:
            return

        max_seen = max(float(tr.max_price_seen or tr.entry_price), price)
        min_seen = min(float(tr.min_price_seen or tr.entry_price), price)
        mae, mfe = _mae_mfe(tr.direction, tr.entry_price, min_seen, max_seen)

        signed_move = _signed_price_move_pct(tr.direction, tr.entry_price, price)
        pnl_lev = signed_move * float(tr.leverage)

        patch = {
            "last_price": float(price),
            "last_update_at": tr.last_update_at,  # keep old if journal updates it elsewhere
            "max_price_seen": float(max_seen),
            "min_price_seen": float(min_seen),
            "mae_pct": float(mae),
            "mfe_pct": float(mfe),
            "pnl_leveraged_pct": float(pnl_lev),
        }
        # set update timestamp (string) by journal helper (no circular)
        from datetime import datetime, timezone

        patch["last_update_at"] = datetime.now(timezone.utc).isoformat()
        self.journal.update_trade(tr.trade_id, patch)

        # Close conditions
        if pnl_lev <= self.cfg.fail_pnl_leveraged_pct:
            self.journal.close_trade(
                tr.trade_id,
                status="failed",
                exit_price=float(price),
                pnl_leveraged_pct=float(pnl_lev),
                fail_reason="pnl_leveraged_le_fail_threshold",
            )
            logging.info("TradeTracker: FAIL closed %s (%s) pnl=%.1f%%", tr.trade_id, tr.symbol, pnl_lev)
            return

        if self.cfg.close_on_tp1:
            if tr.tp1 is None:
                return
            if "Short" in tr.direction:
                tp_hit = price <= tr.tp1
            else:
                tp_hit = price >= tr.tp1
            if tp_hit:
                self.journal.close_trade(
                    tr.trade_id,
                    status="tp1_hit",
                    exit_price=float(tr.tp1),
                    pnl_leveraged_pct=float(_signed_price_move_pct(tr.direction, tr.entry_price, tr.tp1) * tr.leverage),
                    fail_reason=None,
                )
                logging.info("TradeTracker: TP1 closed %s (%s)", tr.trade_id, tr.symbol)


