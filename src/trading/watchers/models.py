from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List


@dataclass
class NewsPulse:
    """Новостной импульс для влияния на сигнал."""

    timestamp: datetime
    text: str
    importance: int  # 1-5, где 5 - максимально важно
    symbols: List[str]  # Упомянутые символы (BTC, ETH и т.д.)
    source: str = "unknown"
    sentiment: str = "neutral"  # bullish, bearish, neutral
    category: str = "general"  # regulation, institutional, hack, listing, etc.
    url: str = ""
    scope: str = "unknown"  # market-wide | asset-specific | unknown
    severity: int = 0  # 0-100
    summary: str = ""  # 1-2 предложения
    raw: Dict = field(default_factory=dict)


@dataclass
class NewsAnalysis:
    """Результат анализа новостного фона."""

    overall_sentiment: str  # bullish, bearish, neutral
    sentiment_score: float  # -100 to +100
    key_events: List[NewsPulse]
    affected_symbols: Dict[str, str]  # symbol -> sentiment
    summary: str


