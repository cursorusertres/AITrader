from __future__ import annotations

from typing import List, Tuple

import feedparser


def fetch_latest_titles(urls: List[str], limit: int = 3) -> List[Tuple[str, str]]:
    items: List[Tuple[str, str]] = []
    for url in urls:
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries[:limit]:
                items.append((entry.title, entry.link))
        except Exception:
            continue
    # dedupe by title
    seen = set()
    unique: List[Tuple[str, str]] = []
    for t, l in items:
        if t not in seen:
            seen.add(t)
            unique.append((t, l))
    return unique[:limit]


