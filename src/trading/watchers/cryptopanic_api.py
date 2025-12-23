from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx

from .models import NewsPulse


class CryptoPanicAPIClient:
    """
    CryptoPanic API client (primary news source).
    Docs: https://cryptopanic.com/developers/api/
    """

    def __init__(self, api_key: str, *, base_url: str = "https://cryptopanic.com/api/v1") -> None:
        self.api_key = api_key.strip()
        self.base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(base_url=self.base_url, timeout=15.0, follow_redirects=True)

    async def close(self) -> None:
        await self._client.aclose()

    async def fetch_latest(self, limit: int = 30) -> List[NewsPulse]:
        if not self.api_key:
            return []

        params = {
            "auth_token": self.api_key,
            "public": "true",
            "kind": "news",
        }
        try:
            resp = await self._client.get("/posts/", params=params)
            resp.raise_for_status()
            data: Dict[str, Any] = resp.json()
        except Exception as e:
            logging.debug(f"CryptoPanic API fetch failed: {e}")
            return []

        results = data.get("results") or []
        pulses: List[NewsPulse] = []
        for item in results[:limit]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            url = str(item.get("url") or item.get("link") or "").strip()
            if not title:
                continue

            # timestamp
            ts = datetime.now(timezone.utc)
            try:
                published = item.get("published_at")
                if isinstance(published, str) and published:
                    # usually ISO
                    ts = datetime.fromisoformat(published.replace("Z", "+00:00"))
            except Exception:
                pass

            # currencies -> symbols
            symbols: List[str] = []
            for c in item.get("currencies") or []:
                if isinstance(c, dict) and c.get("code"):
                    symbols.append(str(c["code"]).upper())

            # importance/sentiment heuristic from votes (LLM будет более точным при включении)
            importance = 2
            sentiment = "neutral"
            try:
                votes = item.get("votes") or {}
                pos = int(votes.get("positive", 0) or 0)
                neg = int(votes.get("negative", 0) or 0)
                imp = int(votes.get("important", 0) or 0)
                if imp > 0:
                    importance = 4 if imp < 5 else 5
                if pos > neg + 1:
                    sentiment = "bullish"
                elif neg > pos + 1:
                    sentiment = "bearish"
            except Exception:
                pass

            pulses.append(
                NewsPulse(
                    timestamp=ts,
                    text=title,
                    importance=max(1, min(5, importance)),
                    symbols=symbols,
                    source="CryptoPanicAPI",
                    sentiment=sentiment,
                    category="general",
                    url=url,
                    scope="asset-specific" if symbols else "market-wide",
                    severity=0,
                    summary="",
                    raw={"cryptopanic": item},
                )
            )
        return pulses


