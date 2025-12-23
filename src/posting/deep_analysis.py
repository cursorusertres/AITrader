"""
Модуль глубокого анализа для генерации профессиональных постов.

Собирает:
- Multi-timeframe данные (15m, 1h, 4h, 1d)
- Smart Money (OI, Funding, LS ratio)
- Volume Profile (POC, VA)
- Структура рынка (тренд, диапазон, BOS)
- Ключевые уровни с весами
- ATR и волатильность
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import numpy as np

from src.data.exchanges import fetch_ohlcv
from src.charts.plot import ohlcv_to_dataframe
from src.indicators.tech import add_indicators, find_support_resistance_levels
from src.indicators.professional import (
    calculate_volume_profile,
    find_psychological_levels,
    find_strong_support_resistance,
    VolumeProfile,
    PsychologicalLevels,
)
from src.trading.data_clients.bybit import BybitDataClient


@dataclass
class TimeframeAnalysis:
    """Анализ одного таймфрейма."""
    timeframe: str
    df: pd.DataFrame
    trend: str  # bullish, bearish, range
    trend_strength: float  # 0-100
    rsi: float
    adx: float
    atr: float
    atr_pct: float  # ATR как % от цены
    ema_position: str  # bullish, bearish, mixed
    volume_trend: str  # increasing, decreasing, stable
    key_levels: List[float]
    notes: List[str] = field(default_factory=list)


@dataclass
class SmartMoneyData:
    """Smart Money индикаторы."""
    open_interest: float
    oi_change_pct: float
    oi_trend: str  # increasing, decreasing, stable
    funding_rate: float
    funding_sentiment: str  # bullish_crowded, bearish_crowded, neutral
    long_short_ratio: float
    ls_sentiment: str  # longs_dominant, shorts_dominant, balanced


@dataclass
class MarketStructure:
    """Структура рынка."""
    current_price: float
    trend_bias: str  # bullish, bearish, neutral
    range_high: float
    range_low: float
    range_pct: float
    nearest_support: float
    nearest_resistance: float
    distance_to_support_pct: float
    distance_to_resistance_pct: float
    in_value_area: bool
    poc: Optional[float]  # Point of Control
    psychological_level_above: Optional[float]
    psychological_level_below: Optional[float]
    strong_levels: List[Tuple[float, float]]  # (level, strength)


@dataclass
class DeepAnalysisResult:
    """Полный результат глубокого анализа."""
    symbol: str
    timestamp: datetime
    
    # Ценовые данные
    current_price: float
    change_1h: float
    change_4h: float
    change_24h: float
    high_24h: float
    low_24h: float
    
    # Multi-timeframe
    tf_analysis: Dict[str, TimeframeAnalysis]
    mtf_consensus: str  # bullish, bearish, mixed
    mtf_alignment: float  # 0-100, насколько таймфреймы согласованы
    
    # Smart Money
    smart_money: Optional[SmartMoneyData]
    
    # Структура
    structure: MarketStructure
    
    # Volume Profile
    volume_profile: Optional[VolumeProfile]
    
    # Волатильность
    volatility: str  # high, medium, low
    atr_pct: float
    
    # Ключевые выводы
    key_observations: List[str]
    scenarios: Dict[str, str]  # bullish, bearish сценарии


class DeepAnalyzer:
    """
    Анализатор для сбора всех данных для профессионального поста.
    """
    
    TIMEFRAMES = ["15m", "1h", "4h", "1d"]
    
    def __init__(self, exchanges_priority: List[str] = None):
        self.exchanges = exchanges_priority or ["bybit", "mexc"]
        self._bybit_client: Optional[BybitDataClient] = None
    
    async def _get_bybit_client(self) -> BybitDataClient:
        if self._bybit_client is None:
            self._bybit_client = BybitDataClient()
        return self._bybit_client
    
    async def close(self):
        if self._bybit_client:
            await self._bybit_client.close()
    
    async def analyze(self, symbol: str, primary_tf: str = "1h") -> Optional[DeepAnalysisResult]:
        """
        Выполняет полный глубокий анализ символа.
        """
        logging.info(f"DeepAnalyzer: starting analysis for {symbol}")
        
        try:
            # 1. Получаем данные по всем таймфреймам
            tf_data = await self._fetch_all_timeframes(symbol)
            if not tf_data:
                logging.error(f"DeepAnalyzer: failed to fetch data for {symbol}")
                return None
            
            # 2. Анализируем каждый таймфрейм
            tf_analysis = {}
            for tf, df in tf_data.items():
                analysis = self._analyze_timeframe(tf, df)
                if analysis:
                    tf_analysis[tf] = analysis
            
            if not tf_analysis:
                return None
            
            # 3. Определяем MTF консенсус
            mtf_consensus, mtf_alignment = self._calculate_mtf_consensus(tf_analysis)
            
            # 4. Smart Money данные
            smart_money = await self._fetch_smart_money(symbol)
            
            # 5. Основной датафрейм для структуры
            main_df = tf_data.get(primary_tf)
            if main_df is None or main_df.empty:
                main_df = tf_data.get("1h")
            if main_df is None or (hasattr(main_df, 'empty') and main_df.empty):
                main_df = list(tf_data.values())[0]
            
            # 6. Volume Profile
            volume_profile = calculate_volume_profile(main_df, num_bins=50, lookback=100)
            
            # 7. Структура рынка
            structure = self._analyze_structure(main_df, volume_profile)
            
            # 8. Ценовые изменения
            price_changes = self._calculate_price_changes(tf_data)
            
            # 9. Волатильность
            volatility, atr_pct = self._assess_volatility(tf_analysis)
            
            # 10. Формируем ключевые наблюдения и сценарии
            observations = self._generate_observations(
                tf_analysis, smart_money, structure, mtf_consensus, volatility
            )
            scenarios = self._generate_scenarios(
                structure, tf_analysis, smart_money, mtf_consensus
            )
            
            return DeepAnalysisResult(
                symbol=symbol,
                timestamp=datetime.now(),
                current_price=structure.current_price,
                change_1h=price_changes.get("1h", 0),
                change_4h=price_changes.get("4h", 0),
                change_24h=price_changes.get("24h", 0),
                high_24h=price_changes.get("high_24h", structure.current_price),
                low_24h=price_changes.get("low_24h", structure.current_price),
                tf_analysis=tf_analysis,
                mtf_consensus=mtf_consensus,
                mtf_alignment=mtf_alignment,
                smart_money=smart_money,
                structure=structure,
                volume_profile=volume_profile,
                volatility=volatility,
                atr_pct=atr_pct,
                key_observations=observations,
                scenarios=scenarios,
            )
            
        except Exception as e:
            logging.error(f"DeepAnalyzer: error analyzing {symbol}: {e}", exc_info=True)
            return None
    
    async def _fetch_all_timeframes(self, symbol: str) -> Dict[str, pd.DataFrame]:
        """Получает данные по всем таймфреймам."""
        results = {}
        limits = {"15m": 200, "1h": 200, "4h": 150, "1d": 100}
        
        for tf in self.TIMEFRAMES:
            limit = limits.get(tf, 200)
            ohlcv = None
            
            for exchange in self.exchanges:
                ohlcv = await fetch_ohlcv(exchange, symbol, tf, limit)
                if ohlcv and len(ohlcv) >= 50:
                    break
            
            if ohlcv and len(ohlcv) >= 50:
                df = ohlcv_to_dataframe(ohlcv)
                df = add_indicators(df)
                results[tf] = df
        
        return results
    
    def _analyze_timeframe(self, tf: str, df: pd.DataFrame) -> Optional[TimeframeAnalysis]:
        """Анализирует один таймфрейм."""
        if df is None or len(df) < 50:
            return None
        
        try:
            current = float(df["close"].iloc[-1])
            
            # RSI
            rsi = float(df["rsi"].iloc[-1]) if "rsi" in df.columns else 50
            
            # ADX
            adx = float(df["adx"].iloc[-1]) if "adx" in df.columns else 25
            
            # ATR
            atr = float(df["atr"].iloc[-1]) if "atr" in df.columns else 0
            atr_pct = (atr / current * 100) if current > 0 else 0
            
            # EMA позиция
            ema_position = self._determine_ema_position(df)
            
            # Тренд
            trend, trend_strength = self._determine_trend(df, adx, ema_position)
            
            # Объёмы
            volume_trend = self._analyze_volume_trend(df)
            
            # S/R уровни
            key_levels = find_support_resistance_levels(df, window=10, num_levels=5)
            
            # Notes
            notes = []
            if rsi > 70:
                notes.append("перекуплен")
            elif rsi < 30:
                notes.append("перепродан")
            if adx > 40:
                notes.append("сильный тренд")
            elif adx < 20:
                notes.append("слабый тренд/флэт")
            if volume_trend == "increasing":
                notes.append("объёмы растут")
            
            return TimeframeAnalysis(
                timeframe=tf,
                df=df,
                trend=trend,
                trend_strength=trend_strength,
                rsi=rsi,
                adx=adx,
                atr=atr,
                atr_pct=atr_pct,
                ema_position=ema_position,
                volume_trend=volume_trend,
                key_levels=key_levels,
                notes=notes,
            )
        except Exception as e:
            logging.warning(f"Failed to analyze {tf}: {e}")
            return None
    
    def _determine_ema_position(self, df: pd.DataFrame) -> str:
        """Определяет позицию относительно EMA."""
        current = float(df["close"].iloc[-1])
        
        ema20 = float(df["ema20"].iloc[-1]) if "ema20" in df.columns else current
        ema50 = float(df["ema50"].iloc[-1]) if "ema50" in df.columns else current
        
        if current > ema20 > ema50:
            return "bullish"
        elif current < ema20 < ema50:
            return "bearish"
        return "mixed"
    
    def _determine_trend(self, df: pd.DataFrame, adx: float, ema_position: str) -> Tuple[str, float]:
        """Определяет тренд и его силу."""
        # Базовая сила из ADX
        strength = min(adx, 60)  # Нормализуем до 60
        
        # Смотрим на последние свечи
        closes = df["close"].tail(20).values
        if len(closes) < 20:
            return "range", 30
        
        # Линейная регрессия для направления
        x = np.arange(len(closes))
        slope = np.polyfit(x, closes, 1)[0]
        slope_pct = (slope / closes[-1]) * 100 * len(closes)
        
        if slope_pct > 0.5 and ema_position in ("bullish", "mixed"):
            trend = "bullish"
            strength = min(strength + 20, 100) if ema_position == "bullish" else strength
        elif slope_pct < -0.5 and ema_position in ("bearish", "mixed"):
            trend = "bearish"
            strength = min(strength + 20, 100) if ema_position == "bearish" else strength
        else:
            trend = "range"
            strength = max(30, strength - 10)
        
        return trend, strength
    
    def _analyze_volume_trend(self, df: pd.DataFrame) -> str:
        """Анализирует тренд объёмов."""
        if "volume" not in df.columns:
            return "stable"
        
        recent = df["volume"].tail(5).mean()
        older = df["volume"].tail(20).head(15).mean()
        
        if recent > older * 1.3:
            return "increasing"
        elif recent < older * 0.7:
            return "decreasing"
        return "stable"
    
    def _calculate_mtf_consensus(self, tf_analysis: Dict[str, TimeframeAnalysis]) -> Tuple[str, float]:
        """Рассчитывает консенсус между таймфреймами."""
        if not tf_analysis:
            return "mixed", 0
        
        bullish_count = 0
        bearish_count = 0
        total_weight = 0
        
        # Веса таймфреймов (старшие важнее)
        weights = {"15m": 1, "1h": 2, "4h": 3, "1d": 4}
        
        for tf, analysis in tf_analysis.items():
            weight = weights.get(tf, 1)
            total_weight += weight
            
            if analysis.trend == "bullish":
                bullish_count += weight
            elif analysis.trend == "bearish":
                bearish_count += weight
        
        if total_weight == 0:
            return "mixed", 0
        
        bullish_ratio = bullish_count / total_weight
        bearish_ratio = bearish_count / total_weight
        
        alignment = max(bullish_ratio, bearish_ratio) * 100
        
        if bullish_ratio > 0.6:
            return "bullish", alignment
        elif bearish_ratio > 0.6:
            return "bearish", alignment
        return "mixed", alignment
    
    async def _fetch_smart_money(self, symbol: str) -> Optional[SmartMoneyData]:
        """Получает Smart Money данные."""
        try:
            client = await self._get_bybit_client()
            
            # OI
            oi_data = await client.fetch_open_interest(symbol)
            oi = 0.0
            oi_change = 0.0
            oi_trend = "stable"
            if oi_data:
                oi = oi_data[-1]["value"]
                if len(oi_data) >= 2:
                    prev_oi = oi_data[-2]["value"]
                    if prev_oi > 0:
                        oi_change = ((oi - prev_oi) / prev_oi) * 100
                        if oi_change > 3:
                            oi_trend = "increasing"
                        elif oi_change < -3:
                            oi_trend = "decreasing"
            
            # Funding
            funding_data = await client.fetch_funding_rate(symbol)
            funding = 0.0
            funding_sentiment = "neutral"
            if funding_data:
                funding = funding_data[-1]["rate"]
                if funding > 0.0005:
                    funding_sentiment = "bullish_crowded"
                elif funding < -0.0005:
                    funding_sentiment = "bearish_crowded"
            
            # LS ratio
            ls_data = await client.fetch_long_short_ratio(symbol)
            ls_ratio = 1.0
            ls_sentiment = "balanced"
            if ls_data:
                ls_ratio = ls_data[-1]["long_short_ratio"]
                if ls_ratio > 1.5:
                    ls_sentiment = "longs_dominant"
                elif ls_ratio < 0.7:
                    ls_sentiment = "shorts_dominant"
            
            return SmartMoneyData(
                open_interest=oi,
                oi_change_pct=oi_change,
                oi_trend=oi_trend,
                funding_rate=funding,
                funding_sentiment=funding_sentiment,
                long_short_ratio=ls_ratio,
                ls_sentiment=ls_sentiment,
            )
        except Exception as e:
            logging.warning(f"Failed to fetch smart money for {symbol}: {e}")
            return None
    
    def _analyze_structure(self, df: pd.DataFrame, vp: Optional[VolumeProfile]) -> MarketStructure:
        """Анализирует структуру рынка."""
        current = float(df["close"].iloc[-1])
        
        # Диапазон за последние 24 свечи (примерно сутки для 1h)
        recent = df.tail(24)
        range_high = float(recent["high"].max())
        range_low = float(recent["low"].min())
        range_pct = ((range_high - range_low) / range_low * 100) if range_low > 0 else 0
        
        # S/R уровни
        sr_levels = find_support_resistance_levels(df, window=10, num_levels=5)
        resistances = [l for l in sr_levels if l > current]
        supports = [l for l in sr_levels if l < current]
        
        nearest_r = min(resistances) if resistances else current * 1.05
        nearest_s = max(supports) if supports else current * 0.95
        
        dist_r = ((nearest_r - current) / current * 100)
        dist_s = ((current - nearest_s) / current * 100)
        
        # Volume Profile
        poc = vp.poc if vp else None
        in_va = False
        if vp:
            in_va = vp.value_area_low <= current <= vp.value_area_high
        
        # Психологические уровни
        psych = find_psychological_levels(current, (range_low * 0.9, range_high * 1.1))
        
        # Сильные уровни
        strong_levels = find_strong_support_resistance(df, vp, psych, num_levels=5)
        
        # Тренд bias
        ema50 = float(df["ema50"].iloc[-1]) if "ema50" in df.columns else current
        if current > ema50 * 1.02:
            trend_bias = "bullish"
        elif current < ema50 * 0.98:
            trend_bias = "bearish"
        else:
            trend_bias = "neutral"
        
        return MarketStructure(
            current_price=current,
            trend_bias=trend_bias,
            range_high=range_high,
            range_low=range_low,
            range_pct=range_pct,
            nearest_support=nearest_s,
            nearest_resistance=nearest_r,
            distance_to_support_pct=dist_s,
            distance_to_resistance_pct=dist_r,
            in_value_area=in_va,
            poc=poc,
            psychological_level_above=psych.nearest_above,
            psychological_level_below=psych.nearest_below,
            strong_levels=strong_levels,
        )
    
    def _calculate_price_changes(self, tf_data: Dict[str, pd.DataFrame]) -> Dict[str, float]:
        """Рассчитывает изменения цены."""
        changes = {}
        
        # 1h change
        if "1h" in tf_data and len(tf_data["1h"]) >= 2:
            df = tf_data["1h"]
            current = float(df["close"].iloc[-1])
            prev = float(df["close"].iloc[-2])
            changes["1h"] = ((current - prev) / prev * 100) if prev > 0 else 0
        
        # 4h change
        if "4h" in tf_data and len(tf_data["4h"]) >= 2:
            df = tf_data["4h"]
            current = float(df["close"].iloc[-1])
            prev = float(df["close"].iloc[-2])
            changes["4h"] = ((current - prev) / prev * 100) if prev > 0 else 0
        
        # 24h change
        if "1h" in tf_data and len(tf_data["1h"]) >= 24:
            df = tf_data["1h"]
            current = float(df["close"].iloc[-1])
            prev = float(df["close"].iloc[-24])
            changes["24h"] = ((current - prev) / prev * 100) if prev > 0 else 0
            changes["high_24h"] = float(df.tail(24)["high"].max())
            changes["low_24h"] = float(df.tail(24)["low"].min())
        elif "4h" in tf_data and len(tf_data["4h"]) >= 6:
            df = tf_data["4h"]
            current = float(df["close"].iloc[-1])
            prev = float(df["close"].iloc[-6])
            changes["24h"] = ((current - prev) / prev * 100) if prev > 0 else 0
            changes["high_24h"] = float(df.tail(6)["high"].max())
            changes["low_24h"] = float(df.tail(6)["low"].min())
        
        return changes
    
    def _assess_volatility(self, tf_analysis: Dict[str, TimeframeAnalysis]) -> Tuple[str, float]:
        """Оценивает волатильность."""
        atr_pcts = []
        for analysis in tf_analysis.values():
            if analysis.atr_pct > 0:
                atr_pcts.append(analysis.atr_pct)
        
        if not atr_pcts:
            return "medium", 2.0
        
        avg_atr = sum(atr_pcts) / len(atr_pcts)
        
        if avg_atr > 5:
            return "high", avg_atr
        elif avg_atr > 2:
            return "medium", avg_atr
        return "low", avg_atr
    
    def _generate_observations(
        self,
        tf_analysis: Dict[str, TimeframeAnalysis],
        smart_money: Optional[SmartMoneyData],
        structure: MarketStructure,
        mtf_consensus: str,
        volatility: str,
    ) -> List[str]:
        """Генерирует ключевые наблюдения."""
        obs = []
        
        # MTF консенсус
        if mtf_consensus == "bullish":
            obs.append("Все таймфреймы указывают на бычий тренд")
        elif mtf_consensus == "bearish":
            obs.append("Все таймфреймы указывают на медвежий тренд")
        else:
            obs.append("Таймфреймы дают смешанные сигналы")
        
        # Позиция в диапазоне
        mid = (structure.range_high + structure.range_low) / 2
        if structure.current_price > mid:
            obs.append(f"Цена в верхней части диапазона ({structure.range_low:.2f}-{structure.range_high:.2f})")
        else:
            obs.append(f"Цена в нижней части диапазона ({structure.range_low:.2f}-{structure.range_high:.2f})")
        
        # Близость к уровням
        if structure.distance_to_resistance_pct < 2:
            obs.append(f"Приближаемся к сопротивлению {structure.nearest_resistance:.2f}")
        if structure.distance_to_support_pct < 2:
            obs.append(f"Приближаемся к поддержке {structure.nearest_support:.2f}")
        
        # Volume Profile
        if structure.in_value_area:
            obs.append("Цена внутри Value Area — зона баланса")
        if structure.poc:
            poc_dist = abs(structure.current_price - structure.poc) / structure.current_price * 100
            if poc_dist < 1:
                obs.append(f"Цена около POC ({structure.poc:.2f})")
        
        # Smart Money
        if smart_money:
            if smart_money.oi_trend == "increasing":
                obs.append(f"OI растёт ({smart_money.oi_change_pct:+.1f}%) — новые позиции открываются")
            elif smart_money.oi_trend == "decreasing":
                obs.append(f"OI падает ({smart_money.oi_change_pct:+.1f}%) — позиции закрываются")
            
            if smart_money.funding_sentiment == "bullish_crowded":
                obs.append("Высокий funding — много лонгов (осторожно!)")
            elif smart_money.funding_sentiment == "bearish_crowded":
                obs.append("Отрицательный funding — много шортов")
        
        # Волатильность
        if volatility == "high":
            obs.append("Волатильность повышена — осторожно с размером позиции")
        elif volatility == "low":
            obs.append("Низкая волатильность — возможен резкий импульс")
        
        # RSI на ключевых TF
        for tf in ["4h", "1d"]:
            if tf in tf_analysis:
                rsi = tf_analysis[tf].rsi
                if rsi > 70:
                    obs.append(f"RSI {tf.upper()} перекуплен ({rsi:.0f})")
                elif rsi < 30:
                    obs.append(f"RSI {tf.upper()} перепродан ({rsi:.0f})")
        
        return obs[:8]  # Ограничиваем количество
    
    def _generate_scenarios(
        self,
        structure: MarketStructure,
        tf_analysis: Dict[str, TimeframeAnalysis],
        smart_money: Optional[SmartMoneyData],
        mtf_consensus: str,
    ) -> Dict[str, str]:
        """Генерирует торговые сценарии (без конкретных входов!)."""
        scenarios = {}
        
        # Бычий сценарий
        bull_triggers = []
        if structure.distance_to_resistance_pct > 3:
            bull_triggers.append(f"пробой {structure.nearest_resistance:.2f}")
        if structure.poc and structure.current_price < structure.poc:
            bull_triggers.append(f"закрепление выше POC ({structure.poc:.2f})")
        
        bull_targets = []
        if structure.psychological_level_above:
            bull_targets.append(f"{structure.psychological_level_above:.2f}")
        bull_targets.append(f"{structure.nearest_resistance:.2f}")
        
        if bull_triggers:
            scenarios["bullish"] = f"При {bull_triggers[0]} смотрим к {', '.join(bull_targets[:2])}"
        else:
            scenarios["bullish"] = f"Цели роста: {', '.join(bull_targets[:2])}"
        
        # Медвежий сценарий
        bear_triggers = []
        if structure.distance_to_support_pct > 3:
            bear_triggers.append(f"пробой {structure.nearest_support:.2f}")
        
        bear_targets = []
        if structure.psychological_level_below:
            bear_targets.append(f"{structure.psychological_level_below:.2f}")
        bear_targets.append(f"{structure.nearest_support:.2f}")
        
        if bear_triggers:
            scenarios["bearish"] = f"При {bear_triggers[0]} смотрим к {', '.join(bear_targets[:2])}"
        else:
            scenarios["bearish"] = f"Цели снижения: {', '.join(bear_targets[:2])}"
        
        # Нейтральный сценарий
        if mtf_consensus == "mixed" or structure.range_pct < 3:
            scenarios["neutral"] = f"Боковик {structure.range_low:.2f}-{structure.range_high:.2f}, жду выхода"
        
        return scenarios


def analysis_to_facts(result: DeepAnalysisResult, news: List[dict] = None) -> Dict[str, Any]:
    """
    Конвертирует результат анализа в структурированные факты для LLM.
    """
    facts = {
        "kind": "deep_analysis",
        "symbol": result.symbol,
        "timestamp": result.timestamp.isoformat(),
        
        "price": {
            "current": round(result.current_price, 4),
            "change_1h": round(result.change_1h, 2),
            "change_4h": round(result.change_4h, 2),
            "change_24h": round(result.change_24h, 2),
            "high_24h": round(result.high_24h, 4),
            "low_24h": round(result.low_24h, 4),
        },
        
        "structure": {
            "trend_bias": result.structure.trend_bias,
            "range": f"{result.structure.range_low:.2f}-{result.structure.range_high:.2f}",
            "support": round(result.structure.nearest_support, 4),
            "resistance": round(result.structure.nearest_resistance, 4),
            "in_value_area": result.structure.in_value_area,
            "poc": round(result.structure.poc, 4) if result.structure.poc else None,
        },
        
        "mtf": {
            "consensus": result.mtf_consensus,
            "alignment": round(result.mtf_alignment, 0),
            "timeframes": {},
        },
        
        "volatility": result.volatility,
        "atr_pct": round(result.atr_pct, 2),
        
        "observations": result.key_observations,
        "scenarios": result.scenarios,
    }
    
    # Добавляем данные по таймфреймам
    for tf, analysis in result.tf_analysis.items():
        facts["mtf"]["timeframes"][tf] = {
            "trend": analysis.trend,
            "rsi": round(analysis.rsi, 0),
            "adx": round(analysis.adx, 0),
            "notes": analysis.notes,
        }
    
    # Smart Money
    if result.smart_money:
        facts["smart_money"] = {
            "oi_change": round(result.smart_money.oi_change_pct, 1),
            "oi_trend": result.smart_money.oi_trend,
            "funding": round(result.smart_money.funding_rate * 100, 4),  # В процентах
            "funding_sentiment": result.smart_money.funding_sentiment,
            "ls_ratio": round(result.smart_money.long_short_ratio, 2),
            "ls_sentiment": result.smart_money.ls_sentiment,
        }
    
    # Новости
    if news:
        facts["news"] = news[:3]
    
    return facts

