from __future__ import annotations

from typing import Dict, List, Optional
import pandas as pd

from src.ai.pipeline import AnalysisPipeline


def build_facts_for_symbol(
    symbol: str,
    df: pd.DataFrame,
    sr_levels: List[float],
    timeframe: str,
    news_items: Optional[List[tuple[str, str]]] = None,
    is_major: bool = False,
) -> Dict:
    current = float(df["close"].iloc[-1])
    recent = df.tail(12)
    high_6h = float(recent["high"].max())
    low_6h = float(recent["low"].min())
    open_6h = float(recent["open"].iloc[0])
    change_pct = (current - open_6h) / max(open_6h, 1e-9) * 100

    resistance = [l for l in sr_levels if l > current]
    support = [l for l in sr_levels if l < current]

    facts: Dict = {
        "symbol": symbol,
        "timeframe": timeframe,
        "is_major": is_major,
        "price": {
            "current": round(current, 4),
            "change_pct_6h": round(change_pct, 3),
            "high_6h": round(high_6h, 4),
            "low_6h": round(low_6h, 4),
        },
        "levels": {
            "nearest_resistance": round(min(resistance) if resistance else current, 4),
            "nearest_support": round(max(support) if support else current, 4),
            "all": [round(x, 4) for x in sr_levels],
        },
    }

    if "rsi" in df.columns:
        facts["indicators"] = {"rsi": float(df["rsi"].iloc[-1])}

    if news_items:
        # Берём 1-2 релевантных
        facts["news"] = [{"title": t, "url": u} for t, u in news_items[:2]]

    return facts


_PIPELINE: Optional[AnalysisPipeline] = None


def generate_with_llm(facts: Dict, persona_hint: Optional[str] = None) -> Optional[str]:
    global _PIPELINE
    if _PIPELINE is None:
        _PIPELINE = AnalysisPipeline()
    return _PIPELINE.generate(facts, persona_hint)


