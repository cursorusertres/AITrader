from __future__ import annotations

import asyncio
from typing import List

from src.config import Config
from src.data.exchanges import select_top_altcoins


# Стейблкоины — исключаем из анализа альтов
STABLECOINS = {
    "USDCUSDT", "USDTUSDC", "DAIUSDT", "BUSDUSDT", "TUSDUSDT",
    "USDPUSDT", "FRAXUSDT", "LUSDUSDT", "GUSDUSDT", "PAXUSDT",
    "EURCUSDT", "EURTUSDT", "FDUSDUSDT", "PYUSDUSDT",
}


def is_stablecoin(symbol: str) -> bool:
    """Проверяет, является ли символ стейблкоином."""
    return symbol.upper() in STABLECOINS


async def build_watchlist(cfg: Config) -> List[str]:
    static_pairs = list(cfg.markets.pairs_static)
    alts = await select_top_altcoins(
        exchange_order=cfg.markets.exchanges_priority,
        max_count=cfg.markets.altcoins_max_count,
        min_volume_usdt_24h=cfg.markets.alt_min_volume_usdt_24h,
        min_price_usdt=cfg.markets.alt_min_price_usdt,
    )
    # Ensure uniqueness, preserve order, and EXCLUDE stablecoins
    seen = set()
    combined: List[str] = []
    for s in static_pairs + alts:
        if s not in seen and not is_stablecoin(s):
            seen.add(s)
            combined.append(s)
    return combined



