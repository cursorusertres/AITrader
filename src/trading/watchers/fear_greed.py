from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, Tuple

import httpx


@dataclass
class FearGreedValue:
    value: int  # 0..100
    classification: str
    timestamp: datetime


class FearGreedClient:
    """
    alternative.me Fear & Greed Index
    Endpoint: https://api.alternative.me/fng/
    """

    def __init__(self) -> None:
        self._client = httpx.AsyncClient(timeout=10.0, follow_redirects=True)
        self._cache: Optional[FearGreedValue] = None
        self._cache_ts: float = 0.0

    async def close(self) -> None:
        await self._client.aclose()

    async def fetch_latest(self, *, cache_ttl_sec: int = 300) -> Optional[FearGreedValue]:
        import time

        now = time.time()
        if self._cache and (now - self._cache_ts) < cache_ttl_sec:
            return self._cache

        try:
            resp = await self._client.get("https://api.alternative.me/fng/", params={"limit": 1, "format": "json"})
            resp.raise_for_status()
            data = resp.json()
            items = (data or {}).get("data") or []
            if not items:
                return None
            it = items[0]
            val = int(it.get("value", 0))
            classification = str(it.get("value_classification", "") or "unknown")
            ts = datetime.now(timezone.utc)
            out = FearGreedValue(value=max(0, min(100, val)), classification=classification, timestamp=ts)
            self._cache = out
            self._cache_ts = now
            return out
        except Exception as e:
            logging.debug(f"FearGreedClient: fetch failed: {e}")
            return None


