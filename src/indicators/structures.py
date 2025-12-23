from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np
import pandas as pd


@dataclass
class RangeBox:
    low: float
    high: float
    start_idx: int
    end_idx: int


@dataclass
class Sweep:
    kind: str  # 'high' | 'low'
    price: float
    idx: int


@dataclass
class Bos:
    kind: str  # 'bull' | 'bear'
    price: float
    idx: int


@dataclass
class Fvg:
    kind: str  # 'up' | 'down'
    top: float
    bottom: float
    idx: int


def detect_range(df: pd.DataFrame, lookback: int = 80, min_bars: int = 25, max_width_pct: float = 2.0) -> Optional[RangeBox]:
    data = df.tail(lookback)
    highs = data["high"].values
    lows = data["low"].values
    for size in range(lookback, min_bars - 1, -1):
        h = highs[-size:]
        l = lows[-size:]
        width_pct = (h.max() - l.min()) / max(l.min(), 1e-9) * 100.0
        if width_pct <= max_width_pct:
            start_idx = len(df) - size
            end_idx = len(df) - 1
            return RangeBox(low=float(l.min()), high=float(h.max()), start_idx=start_idx, end_idx=end_idx)
    return None


def _swing_highs(df: pd.DataFrame, w: int = 2) -> List[int]:
    idxs: List[int] = []
    for i in range(w, len(df) - w):
        if df["high"].iloc[i] == df["high"].iloc[i - w:i + w + 1].max():
            idxs.append(i)
    return idxs


def _swing_lows(df: pd.DataFrame, w: int = 2) -> List[int]:
    idxs: List[int] = []
    for i in range(w, len(df) - w):
        if df["low"].iloc[i] == df["low"].iloc[i - w:i + w + 1].min():
            idxs.append(i)
    return idxs


def detect_sweeps(df: pd.DataFrame, tolerance: float = 0.0015) -> List[Sweep]:
    """Поиск ликвидити‑свипов: обновили хай/лоу и закрылись обратно в диапазоне."""
    sweeps: List[Sweep] = []
    sh = _swing_highs(df)
    sl = _swing_lows(df)
    close = df["close"].values
    high = df["high"].values
    low = df["low"].values
    for i in sh[-8:]:
        # перебили предыдущий свинг‑хай
        prevs = [j for j in sh if j < i]
        if not prevs:
            continue
        prev = prevs[-1]
        if high[i] > high[prev] * (1 + tolerance) and close[i] < high[prev]:
            sweeps.append(Sweep(kind="high", price=float(high[i]), idx=i))
    for i in sl[-8:]:
        prevs = [j for j in sl if j < i]
        if not prevs:
            continue
        prev = prevs[-1]
        if low[i] < low[prev] * (1 - tolerance) and close[i] > low[prev]:
            sweeps.append(Sweep(kind="low", price=float(low[i]), idx=i))
    return sweeps


def detect_bos(df: pd.DataFrame) -> Optional[Bos]:
    """Break of Structure по последним свингам."""
    sh = _swing_highs(df)
    sl = _swing_lows(df)
    if len(sh) < 2 or len(sl) < 2:
        return None
    last_close = df["close"].iloc[-1]
    last_high = df["high"].iloc[sh[-1]] if sh else 0
    prev_high = df["high"].iloc[sh[-2]] if len(sh) > 1 else 0
    last_low = df["low"].iloc[sl[-1]] if sl else float('inf')
    prev_low = df["low"].iloc[sl[-2]] if len(sl) > 1 else float('inf')
    
    # Проверяем пробой структуры
    if last_close > max(last_high, prev_high) * 1.001:  # с небольшим запасом
        return Bos(kind="bull", price=float(last_close), idx=len(df) - 1)
    if last_close < min(last_low, prev_low) * 0.999:
        return Bos(kind="bear", price=float(last_close), idx=len(df) - 1)
    return None


def detect_fvg(df: pd.DataFrame, lookback: int = 80) -> List[Fvg]:
    """Fair Value Gap (простое правило 3 свечей)."""
    fvgs: List[Fvg] = []
    h = df["high"].values
    l = df["low"].values
    n = len(df)
    start = max(2, n - lookback)
    for i in range(start, n - 1):
        # бычий FVG: low[i] > high[i-2]
        if l[i] > h[i - 2]:
            fvgs.append(Fvg(kind="up", top=float(l[i]), bottom=float(h[i - 2]), idx=i))
        # медвежий FVG: high[i] < low[i-2]
        if h[i] < l[i - 2]:
            fvgs.append(Fvg(kind="down", top=float(l[i - 2]), bottom=float(h[i]), idx=i))
    return fvgs


