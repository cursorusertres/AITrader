from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

import numpy as np
import pandas as pd


@dataclass
class FeatureBundle:
    symbol: str
    timeframe: str
    df: pd.DataFrame
    trend_bias: str
    adx: float
    atr: float
    rsi: float
    ema_position: str
    volume_spike: bool
    oi_delta_pct: float
    funding_rate: Optional[float]
    long_short_ratio: Optional[float]
    notes: List[str]
    raw: Optional[Dict] = None  # Для хранения дополнительных данных


class FeatureBuilder:
    """
    Собирает индикаторы и признаки для сигнал-движка.
    """

    def __init__(self, min_history: int = 200) -> None:
        self.min_history = min_history

    def build(
        self,
        symbol: str,
        timeframe: str,
        candles: List[Dict],
        open_interest: Optional[List[Dict]] = None,
        funding: Optional[List[Dict]] = None,
        long_short: Optional[List[Dict]] = None,
    ) -> Optional[FeatureBundle]:
        import logging
        
        if not candles:
            logging.debug(f"FeatureBuilder: {symbol} - empty candles list")
            return None
            
        if len(candles) < self.min_history:
            logging.debug(f"FeatureBuilder: {symbol} - insufficient candles ({len(candles)} < {self.min_history})")
            return None

        try:
            df = pd.DataFrame(candles)
            if df.empty:
                logging.debug(f"FeatureBuilder: {symbol} - DataFrame is empty")
                return None
                
            df = df.sort_values("ts").reset_index(drop=True)
            df["close"] = df["close"].astype(float)
            df["high"] = df["high"].astype(float)
            df["low"] = df["low"].astype(float)
            df["volume"] = df["volume"].astype(float)
        except Exception as e:
            logging.warning(f"FeatureBuilder: {symbol} - DataFrame creation failed: {e}")
            return None

        notes: List[str] = []
        raw_extra: Dict = {}

        df["ema21"] = df["close"].ewm(span=21).mean()
        df["ema50"] = df["close"].ewm(span=50).mean()
        df["ema200"] = df["close"].ewm(span=200).mean()
        df["rsi"] = self._rsi(df["close"], period=14)
        df["atr"] = self._atr(df, period=14)
        df["adx"] = self._adx(df, period=14)

        # Secondary indicators (для modifiers, не для ядра)
        try:
            # MACD 12/26/9
            ema12 = df["close"].ewm(span=12).mean()
            ema26 = df["close"].ewm(span=26).mean()
            macd = ema12 - ema26
            macd_signal = macd.ewm(span=9).mean()
            macd_hist = macd - macd_signal
            raw_extra["macd"] = float(macd.iloc[-1])
            raw_extra["macd_signal"] = float(macd_signal.iloc[-1])
            raw_extra["macd_hist"] = float(macd_hist.iloc[-1])
        except Exception:
            pass

        try:
            # Bollinger Bands 20, 2σ
            mid = df["close"].rolling(window=20).mean()
            std = df["close"].rolling(window=20).std()
            upper = mid + 2 * std
            lower = mid - 2 * std
            close_last = float(df["close"].iloc[-1])
            upper_last = float(upper.iloc[-1]) if not pd.isna(upper.iloc[-1]) else close_last
            lower_last = float(lower.iloc[-1]) if not pd.isna(lower.iloc[-1]) else close_last
            mid_last = float(mid.iloc[-1]) if not pd.isna(mid.iloc[-1]) else close_last
            width = (upper_last - lower_last)
            bb_width_pct = (width / close_last) * 100 if close_last > 0 else 0.0
            bb_pos = (close_last - lower_last) / width if width > 0 else 0.5
            raw_extra["bb_upper"] = upper_last
            raw_extra["bb_lower"] = lower_last
            raw_extra["bb_mid"] = mid_last
            raw_extra["bb_width_pct"] = float(bb_width_pct)
            raw_extra["bb_pos"] = float(bb_pos)
        except Exception:
            pass

        # VWAP / Anchored VWAP (contextual levels)
        try:
            tp = (df["high"] + df["low"] + df["close"]) / 3.0
            vol = df["volume"].replace(0, np.nan).fillna(0.0)
            pv = (tp * vol).fillna(0.0)
            cum_vol = vol.cumsum().replace(0, np.nan)
            vwap_series = pv.cumsum() / cum_vol
            vwap_last = float(vwap_series.iloc[-1]) if not pd.isna(vwap_series.iloc[-1]) else float(df["close"].iloc[-1])
            close_last = float(df["close"].iloc[-1])
            raw_extra["vwap"] = vwap_last
            raw_extra["vwap_dist_pct"] = ((close_last - vwap_last) / close_last) * 100 if close_last > 0 else 0.0

            # Simple swing anchors (window=5)
            w = 5
            lows = df["low"].values
            highs = df["high"].values
            anchor_low_idx = None
            anchor_high_idx = None
            # scan last 120 bars максимум
            start_i = max(0, len(df) - 120)
            for i in range(len(df) - w - 1, start_i + w, -1):
                lo = lows[i]
                hi = highs[i]
                if anchor_low_idx is None and lo == min(lows[i - w : i + w + 1]):
                    anchor_low_idx = i
                if anchor_high_idx is None and hi == max(highs[i - w : i + w + 1]):
                    anchor_high_idx = i
                if anchor_low_idx is not None and anchor_high_idx is not None:
                    break

            def anchored_vwap(anchor_idx: int) -> float:
                seg_tp = tp.iloc[anchor_idx:]
                seg_vol = vol.iloc[anchor_idx:].replace(0, np.nan).fillna(0.0)
                seg_pv = (seg_tp * seg_vol).fillna(0.0).cumsum()
                seg_cv = seg_vol.cumsum().replace(0, np.nan)
                av = (seg_pv / seg_cv).iloc[-1]
                return float(av) if not pd.isna(av) else close_last

            if anchor_low_idx is not None:
                raw_extra["avwap_from_swing_low"] = anchored_vwap(anchor_low_idx)
                raw_extra["avwap_low_anchor_idx"] = int(anchor_low_idx)
            if anchor_high_idx is not None:
                raw_extra["avwap_from_swing_high"] = anchored_vwap(anchor_high_idx)
                raw_extra["avwap_high_anchor_idx"] = int(anchor_high_idx)

            # Unified structure for SignalEngine (so it can treat VWAP as contextual levels)
            raw_extra["vwap_levels"] = {
                "vwap": raw_extra.get("vwap"),
                "anchored_from_swing_low": raw_extra.get("avwap_from_swing_low"),
                "anchored_from_swing_high": raw_extra.get("avwap_from_swing_high"),
            }
        except Exception:
            pass

        close = df["close"].iloc[-1]
        ema_position = self._determine_ema_position(close, df)
        trend_bias = self._trend_bias(close, df)

        volume_spike = self._detect_volume_spike(df)

        funding_rate = funding[-1]["rate"] if funding else None
        long_short_ratio = long_short[-1]["long_short_ratio"] if long_short else None

        oi_delta_pct = 0.0
        if open_interest and len(open_interest) >= 2:
            first = open_interest[-2]["value"]
            last = open_interest[-1]["value"]
            if first > 0:
                oi_delta_pct = (last - first) / first * 100.0
            notes.append(f"OI Δ {oi_delta_pct:+.1f}%")

        if volume_spike:
            notes.append("volume spike")
        if funding_rate is not None:
            notes.append(f"funding {funding_rate:+.4%}")
        if long_short_ratio:
            notes.append(f"LS ratio {long_short_ratio:.2f}")

        bundle = FeatureBundle(
            symbol=symbol,
            timeframe=timeframe,
            df=df,
            trend_bias=trend_bias,
            adx=float(df["adx"].iloc[-1]),
            atr=float(df["atr"].iloc[-1]),
            rsi=float(df["rsi"].iloc[-1]),
            ema_position=ema_position,
            volume_spike=volume_spike,
            oi_delta_pct=oi_delta_pct,
            funding_rate=funding_rate,
            long_short_ratio=long_short_ratio,
            notes=notes,
        )
        if raw_extra:
            bundle.raw = raw_extra
        return bundle

    @staticmethod
    def _rsi(series: pd.Series, period: int = 14) -> pd.Series:
        delta = series.diff()
        gain = (delta.where(delta > 0, 0)).rolling(window=period).mean()
        loss = (-delta.where(delta < 0, 0)).rolling(window=period).mean()
        rs = gain / loss.replace(0, np.nan)
        rsi = 100 - (100 / (1 + rs))
        return rsi.bfill().fillna(50)

    @staticmethod
    def _atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
        high_low = df["high"] - df["low"]
        high_close = (df["high"] - df["close"].shift()).abs()
        low_close = (df["low"] - df["close"].shift()).abs()
        tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
        atr = tr.rolling(window=period).mean()
        return atr.bfill()

    @staticmethod
    def _adx(df: pd.DataFrame, period: int = 14) -> pd.Series:
        high = df["high"]
        low = df["low"]
        close = df["close"]
        plus_dm = high.diff()
        minus_dm = low.shift().subtract(low)
        plus_dm = plus_dm.where((plus_dm > minus_dm) & (plus_dm > 0), 0.0)
        minus_dm = minus_dm.where((minus_dm > plus_dm) & (minus_dm > 0), 0.0)
        tr = FeatureBuilder._atr(df, period)
        plus_di = 100 * (plus_dm.rolling(period).sum() / tr)
        minus_di = 100 * (minus_dm.rolling(period).sum() / tr)
        dx = (abs(plus_di - minus_di) / (plus_di + minus_di).replace(0, np.nan)) * 100
        adx = dx.rolling(period).mean()
        return adx.bfill()

    @staticmethod
    def _determine_ema_position(close: float, df: pd.DataFrame) -> str:
        ema21 = df["ema21"].iloc[-1]
        ema50 = df["ema50"].iloc[-1]
        ema200 = df["ema200"].iloc[-1]
        if close > ema21 > ema50 > ema200:
            return "bullish"
        if close < ema21 < ema50 < ema200:
            return "bearish"
        return "mixed"

    @staticmethod
    def _trend_bias(close: float, df: pd.DataFrame) -> str:
        ema200 = df["ema200"].iloc[-1]
        ema50 = df["ema50"].iloc[-1]
        if close > ema200 and ema50 > ema200:
            return "bullish"
        if close < ema200 and ema50 < ema200:
            return "bearish"
        return "range"

    @staticmethod
    def _detect_volume_spike(df: pd.DataFrame, window: int = 50, multiplier: float = 2.0) -> bool:
        recent = df["volume"].iloc[-1]
        avg = df["volume"].iloc[-window:].mean()
        return bool(avg and recent > avg * multiplier)


