from __future__ import annotations

import pandas as pd
import numpy as np
from ta.trend import EMAIndicator, MACD
from ta.momentum import RSIIndicator
from ta.volatility import BollingerBands
from typing import List, Tuple


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["ema20"] = EMAIndicator(out["close"], window=20).ema_indicator()
    out["ema50"] = EMAIndicator(out["close"], window=50).ema_indicator()
    out["ema200"] = EMAIndicator(out["close"], window=200).ema_indicator()
    rsi = RSIIndicator(out["close"], window=14)
    out["rsi"] = rsi.rsi()
    macd = MACD(out["close"], window_slow=26, window_fast=12, window_sign=9)
    out["macd"] = macd.macd()
    out["macd_signal"] = macd.macd_signal()
    bb = BollingerBands(out["close"], window=20, window_dev=2)
    out["bb_high"] = bb.bollinger_hband()
    out["bb_low"] = bb.bollinger_lband()
    return out


def find_support_resistance_levels(df: pd.DataFrame, window: int = 10, num_levels: int = 3) -> List[float]:
    """Находит ключевые уровни S/R по локальным экстремумам."""
    highs = df["high"].rolling(window=window, center=True).max()
    lows = df["low"].rolling(window=window, center=True).min()
    
    resistance_candidates = []
    support_candidates = []
    
    for i in range(window, len(df) - window):
        if df["high"].iloc[i] == highs.iloc[i]:
            resistance_candidates.append(df["high"].iloc[i])
        if df["low"].iloc[i] == lows.iloc[i]:
            support_candidates.append(df["low"].iloc[i])
    
    # Кластеризация близких уровней
    def cluster_levels(levels: List[float], tolerance: float = 0.005) -> List[float]:
        if not levels:
            return []
        levels = sorted(levels)
        clusters = []
        current_cluster = [levels[0]]
        
        for level in levels[1:]:
            if (level - current_cluster[-1]) / current_cluster[-1] < tolerance:
                current_cluster.append(level)
            else:
                clusters.append(np.mean(current_cluster))
                current_cluster = [level]
        clusters.append(np.mean(current_cluster))
        return clusters
    
    resistance_levels = cluster_levels(resistance_candidates)[-num_levels:]
    support_levels = cluster_levels(support_candidates)[:num_levels]
    
    return sorted(support_levels + resistance_levels)



