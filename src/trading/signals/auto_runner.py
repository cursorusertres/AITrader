from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta, timezone
from typing import List, Optional

from aiogram import Bot

from src.config import SignalsConfig
from src.trading.signals.engine import SignalEngine
from src.trading.watchers import TelegramNewsWatcher, NewsPulse
from src.trading.journal import TradeJournal


class SignalAutoRunner:
    """
    Управляет автоматическими сканами рынка и отправкой сигналов.
    """

    def __init__(
        self,
        bot: Bot,
        engine: SignalEngine,
        config: SignalsConfig,
        output_chat: str,
        news_watcher: Optional[TelegramNewsWatcher] = None,
    ) -> None:
        self.bot = bot
        self.engine = engine
        self.config = config
        self.output_chat = output_chat
        self.news_watcher = news_watcher
        self._tasks: List[asyncio.Task] = []
        self._last_signature: Optional[str] = None
        self._journal = TradeJournal()

    async def start(self) -> None:
        interval = max(1, self.config.scheduling.scan_interval_minutes)
        self._tasks.append(asyncio.create_task(self._interval_loop(interval)))
        self._tasks.append(asyncio.create_task(self._us_open_loop()))
        logging.info("SignalAutoRunner started (interval=%s min)", interval)

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        if self.news_watcher:
            await self.news_watcher.close()

    async def _interval_loop(self, interval_minutes: int) -> None:
        await asyncio.sleep(5)
        while True:
            await self._run_scan(reason="interval")
            await asyncio.sleep(interval_minutes * 60)

    async def _us_open_loop(self) -> None:
        while True:
            next_ts = self._seconds_until_next_us_open()
            await asyncio.sleep(next_ts)
            await self._run_scan(reason="us_open")
            await asyncio.sleep(60)

    def _seconds_until_next_us_open(self) -> int:
        now = datetime.now(timezone.utc)
        times: List[time] = []
        for item in self.config.scheduling.us_open_times_utc:
            try:
                hours, minutes = map(int, item.split(":"))
                times.append(time(hour=hours, minute=minutes, tzinfo=timezone.utc))
            except Exception:
                continue
        if not times:
            return 3600
        next_dt: Optional[datetime] = None
        for t in times:
            candidate = datetime.combine(now.date(), t, tzinfo=timezone.utc)
            if candidate <= now:
                candidate += timedelta(days=1)
            if not next_dt or candidate < next_dt:
                next_dt = candidate
        return max(5, int((next_dt - now).total_seconds()))

    async def _run_scan(self, reason: str) -> None:
        logging.info("SignalAutoRunner: scanning market (%s)", reason)
        news_pulses: Optional[List[NewsPulse]] = None
        if self.news_watcher:
            news_pulses = await self.news_watcher.fetch_recent(limit=20)

        signal = await self.engine.scan_market(news_pulses=news_pulses, allow_forced=False)
        if not signal:
            logging.info("SignalAutoRunner: no signal generated (%s)", reason)
            return

        signature = f"{signal.symbol}:{signal.direction}:{round(signal.entry_price, 4)}:{round(signal.take_profit, 4)}"
        if signature == self._last_signature:
            logging.info("SignalAutoRunner: signal already delivered recently, skipping")
            return

        text = (
            f"⚡ <b>Авто-сигнал ({reason})</b>\n\n"
            f"{signal.format_plain()}\n\n"
            f"Уверенность: {signal.confidence:.0f}%"
        )
        try:
            await self.bot.send_message(self.output_chat, text, parse_mode="HTML")
            self._last_signature = signature
            try:
                self._journal.create_from_signal(signal, source=f"auto:{reason}")
            except Exception as e:
                logging.debug("TradeJournal(auto): failed to store trade: %s", e)
        except Exception as exc:
            logging.error("SignalAutoRunner: failed to send signal: %s", exc)


