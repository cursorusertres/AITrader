"""
Профессиональные индикаторы для торгового анализа:
- Volume Profile (POC, Value Area)
- Психологические уровни
- Order Blocks (институциональные зоны)
- Улучшенный анализ уровней
- Временной анализ (сессии, события)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import List, Tuple, Optional, Dict

import numpy as np
import pandas as pd


# ═══════════════════════════════════════════════════════════════════════════════
# ORDER BLOCKS — зоны институционального интереса
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class OrderBlock:
    """Order Block — зона институционального интереса."""
    type: str  # "bullish" или "bearish"
    high: float  # Верхняя граница зоны
    low: float  # Нижняя граница зоны
    mid: float  # Середина зоны (для TP/SL)
    strength: float  # Сила блока (1-10)
    touches: int  # Количество тестов
    volume: float  # Объем в зоне
    created_at: int  # Индекс свечи где создан
    is_mitigated: bool = False  # Уже отработан?


@dataclass
class OrderBlockAnalysis:
    """Результат анализа Order Blocks."""
    bullish_blocks: List[OrderBlock]  # Бычьи блоки (поддержка)
    bearish_blocks: List[OrderBlock]  # Медвежьи блоки (сопротивление)
    nearest_bullish: Optional[OrderBlock]  # Ближайший бычий блок ниже цены
    nearest_bearish: Optional[OrderBlock]  # Ближайший медвежий блок выше цены


def find_order_blocks(
    df: pd.DataFrame,
    lookback: int = 100,
    min_move_pct: float = 1.0,
    max_blocks: int = 5
) -> OrderBlockAnalysis:
    """
    Находит Order Blocks — зоны где крупные игроки набирали/сбрасывали позиции.
    
    Order Block определяется как:
    1. Свеча перед импульсным движением (>min_move_pct%)
    2. Эта свеча должна иметь повышенный объем
    3. Движение должно быть резким (1-3 свечи)
    
    Args:
        df: DataFrame с OHLCV
        lookback: Сколько свечей анализировать
        min_move_pct: Минимальное движение после OB (%)
        max_blocks: Максимум блоков каждого типа
    
    Returns:
        OrderBlockAnalysis с найденными блоками
    """
    if len(df) < lookback:
        lookback = len(df)
    
    data = df.tail(lookback).reset_index(drop=True)
    current_price = float(data["close"].iloc[-1])
    avg_volume = data["volume"].mean()
    
    bullish_blocks: List[OrderBlock] = []
    bearish_blocks: List[OrderBlock] = []
    
    # Ищем Order Blocks
    for i in range(len(data) - 5):  # Нужно минимум 5 свечей для анализа
        # Проверяем следующие 3 свечи на импульсное движение
        future_high = data["high"].iloc[i+1:i+4].max()
        future_low = data["low"].iloc[i+1:i+4].min()
        candle_close = data["close"].iloc[i]
        candle_open = data["open"].iloc[i]
        candle_high = data["high"].iloc[i]
        candle_low = data["low"].iloc[i]
        candle_volume = data["volume"].iloc[i]
        
        # Бычий Order Block: свеча перед резким ростом
        up_move_pct = ((future_high - candle_close) / candle_close) * 100
        if up_move_pct >= min_move_pct:
            # Проверяем что свеча с повышенным объемом
            if candle_volume >= avg_volume * 1.2:
                # Это потенциальный бычий OB
                ob = OrderBlock(
                    type="bullish",
                    high=candle_high,
                    low=candle_low,
                    mid=(candle_high + candle_low) / 2,
                    strength=min(10, up_move_pct * (candle_volume / avg_volume)),
                    touches=0,
                    volume=candle_volume,
                    created_at=i,
                    is_mitigated=current_price < candle_low  # Пробит?
                )
                
                # Считаем касания
                for j in range(i + 4, len(data)):
                    if data["low"].iloc[j] <= candle_high and data["high"].iloc[j] >= candle_low:
                        ob.touches += 1
                
                if not ob.is_mitigated:
                    bullish_blocks.append(ob)
        
        # Медвежий Order Block: свеча перед резким падением
        down_move_pct = ((candle_close - future_low) / candle_close) * 100
        if down_move_pct >= min_move_pct:
            if candle_volume >= avg_volume * 1.2:
                ob = OrderBlock(
                    type="bearish",
                    high=candle_high,
                    low=candle_low,
                    mid=(candle_high + candle_low) / 2,
                    strength=min(10, down_move_pct * (candle_volume / avg_volume)),
                    touches=0,
                    volume=candle_volume,
                    created_at=i,
                    is_mitigated=current_price > candle_high
                )
                
                for j in range(i + 4, len(data)):
                    if data["low"].iloc[j] <= candle_high and data["high"].iloc[j] >= candle_low:
                        ob.touches += 1
                
                if not ob.is_mitigated:
                    bearish_blocks.append(ob)
    
    # Сортируем по силе и берем топ
    bullish_blocks.sort(key=lambda x: x.strength, reverse=True)
    bearish_blocks.sort(key=lambda x: x.strength, reverse=True)
    
    bullish_blocks = bullish_blocks[:max_blocks]
    bearish_blocks = bearish_blocks[:max_blocks]
    
    # Находим ближайшие к текущей цене
    nearest_bullish = None
    nearest_bearish = None
    
    bullish_below = [ob for ob in bullish_blocks if ob.high < current_price]
    if bullish_below:
        nearest_bullish = max(bullish_below, key=lambda x: x.high)
    
    bearish_above = [ob for ob in bearish_blocks if ob.low > current_price]
    if bearish_above:
        nearest_bearish = min(bearish_above, key=lambda x: x.low)
    
    return OrderBlockAnalysis(
        bullish_blocks=bullish_blocks,
        bearish_blocks=bearish_blocks,
        nearest_bullish=nearest_bullish,
        nearest_bearish=nearest_bearish
    )


# ═══════════════════════════════════════════════════════════════════════════════
# ВРЕМЕННОЙ АНАЛИЗ — сессии и события
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class SessionInfo:
    """Информация о торговой сессии."""
    current_session: str  # "asia", "europe", "us", "overlap"
    session_phase: str  # "opening", "active", "closing", "inactive"
    volatility_expected: str  # "low", "medium", "high", "extreme"
    recommended_action: str  # "trade", "caution", "avoid"
    notes: List[str]


@dataclass
class MarketEvent:
    """Предстоящее рыночное событие."""
    name: str
    time_utc: datetime
    impact: str  # "low", "medium", "high"
    hours_until: float


def analyze_trading_session(current_time: Optional[datetime] = None) -> SessionInfo:
    """
    Анализирует текущую торговую сессию и её характеристики.
    
    Сессии (UTC):
    - Asia: 00:00 - 08:00 (Tokyo, Hong Kong)
    - Europe: 07:00 - 16:00 (London, Frankfurt)
    - US: 13:30 - 21:00 (NY Open - Close)
    - Overlap EU/US: 13:30 - 16:00 (самая волатильная!)
    
    Returns:
        SessionInfo с рекомендациями
    """
    if current_time is None:
        current_time = datetime.now(timezone.utc)
    
    hour = current_time.hour
    minute = current_time.minute
    day_of_week = current_time.weekday()  # 0=Monday, 6=Sunday
    
    notes: List[str] = []
    
    # Выходные — низкая ликвидность
    if day_of_week >= 5:  # Суббота или воскресенье
        return SessionInfo(
            current_session="weekend",
            session_phase="inactive",
            volatility_expected="low",
            recommended_action="avoid",
            notes=["Выходные — низкая ликвидность", "Возможны резкие движения на тонком рынке"]
        )
    
    # Определяем сессию
    current_session = "no_session"
    session_phase = "inactive"
    volatility_expected = "medium"
    recommended_action = "trade"
    
    # Asia Session (00:00 - 08:00 UTC)
    if 0 <= hour < 8:
        current_session = "asia"
        if hour < 1:
            session_phase = "opening"
            notes.append("Открытие азиатской сессии")
        elif hour >= 7:
            session_phase = "closing"
        else:
            session_phase = "active"
        volatility_expected = "low"
        notes.append("Asia: обычно флэт, накопление позиций")
    
    # Europe Session (07:00 - 16:00 UTC)
    elif 7 <= hour < 16:
        current_session = "europe"
        if 7 <= hour < 9:
            session_phase = "opening"
            volatility_expected = "high"
            notes.append("Открытие Европы — часто направленное движение")
        elif hour >= 15:
            session_phase = "closing"
        else:
            session_phase = "active"
            volatility_expected = "medium"
        
        # Overlap с US (13:30 - 16:00)
        if hour >= 13 and (hour > 13 or minute >= 30):
            current_session = "overlap_eu_us"
            volatility_expected = "extreme"
            notes.append("🔥 OVERLAP EU/US — максимальная волатильность!")
            recommended_action = "caution"
    
    # US Session (13:30 - 21:00 UTC)
    elif 13 <= hour < 21:
        if hour >= 13 and (hour > 13 or minute >= 30) and hour < 16:
            current_session = "overlap_eu_us"
            volatility_expected = "extreme"
            session_phase = "opening"
            notes.append("🔥 US Open + EU — максимальная ликвидность")
        elif 13 <= hour < 15:
            current_session = "us"
            session_phase = "opening"
            volatility_expected = "high"
            notes.append("Pre-market US — повышенная волатильность")
        elif 15 <= hour < 18:
            current_session = "us"
            session_phase = "active"
            volatility_expected = "high"
            notes.append("US Active — высокая ликвидность")
        else:
            current_session = "us"
            session_phase = "closing"
            volatility_expected = "medium"
    
    # Проверяем особые времена
    # US Market Open (13:30 UTC / 9:30 EST)
    if hour == 13 and 25 <= minute <= 45:
        notes.insert(0, "⚠️ US MARKET OPEN через несколько минут!")
        volatility_expected = "extreme"
        recommended_action = "caution"
    
    # US Market Close (20:00-21:00 UTC)
    if 20 <= hour < 21:
        notes.append("Закрытие US — возможны резкие движения")
        recommended_action = "caution"
    
    # Понедельник открытие
    if day_of_week == 0 and hour < 2:
        notes.append("Открытие недели — возможны гэпы")
        recommended_action = "caution"
    
    # Пятница вечер
    if day_of_week == 4 and hour >= 18:
        notes.append("Пятница вечер — снижение ликвидности")
        recommended_action = "caution"
    
    return SessionInfo(
        current_session=current_session,
        session_phase=session_phase,
        volatility_expected=volatility_expected,
        recommended_action=recommended_action,
        notes=notes
    )


def get_upcoming_events(hours_ahead: int = 24) -> List[MarketEvent]:
    """
    Возвращает предстоящие важные события.
    
    Примечание: В реальной системе это бы подтягивалось из API 
    (например, ForexFactory, Investing.com Calendar).
    Здесь используем расписание регулярных событий.
    """
    now = datetime.now(timezone.utc)
    events: List[MarketEvent] = []
    
    # Проверяем регулярные события
    day_of_week = now.weekday()
    
    # US Market Open каждый будний день в 13:30 UTC
    if day_of_week < 5:
        us_open = now.replace(hour=13, minute=30, second=0, microsecond=0)
        if us_open < now:
            us_open += timedelta(days=1)
            # Пропускаем выходные
            while us_open.weekday() >= 5:
                us_open += timedelta(days=1)
        
        hours_until = (us_open - now).total_seconds() / 3600
        if hours_until <= hours_ahead:
            events.append(MarketEvent(
                name="US Market Open",
                time_utc=us_open,
                impact="high",
                hours_until=hours_until
            ))
    
    # FOMC meetings (примерно каждые 6 недель по средам в 18:00 UTC)
    # CME expiry (каждую пятницу в 08:00 UTC)
    if day_of_week == 4:  # Пятница
        cme_expiry = now.replace(hour=8, minute=0, second=0, microsecond=0)
        if cme_expiry > now:
            hours_until = (cme_expiry - now).total_seconds() / 3600
            if hours_until <= hours_ahead:
                events.append(MarketEvent(
                    name="CME BTC/ETH Options Expiry",
                    time_utc=cme_expiry,
                    impact="medium",
                    hours_until=hours_until
                ))
    
    # Последняя пятница месяца — Monthly Expiry
    last_day_of_month = (now.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    last_friday = last_day_of_month
    while last_friday.weekday() != 4:
        last_friday -= timedelta(days=1)
    
    if now.date() == last_friday.date():
        events.append(MarketEvent(
            name="Monthly Options Expiry",
            time_utc=last_friday.replace(hour=8, minute=0),
            impact="high",
            hours_until=0
        ))
    
    return sorted(events, key=lambda x: x.hours_until)


# ═══════════════════════════════════════════════════════════════════════════════
# LIQUIDATION LEVELS — уровни ликвидаций как магниты
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class LiquidationLevel:
    """Уровень с высокой концентрацией ликвидаций."""
    price: float
    amount_usd: float  # Объем ликвидаций в USD
    type: str  # "longs" или "shorts"
    strength: float  # 1-10 (насколько это сильный магнит)


@dataclass  
class LiquidationAnalysis:
    """Результат анализа уровней ликвидаций."""
    long_liquidation_zones: List[LiquidationLevel]  # Где ликвидируют лонги (ниже цены)
    short_liquidation_zones: List[LiquidationLevel]  # Где ликвидируют шорты (выше цены)
    nearest_long_liq: Optional[LiquidationLevel]  # Ближайшая зона ликвидаций лонгов
    nearest_short_liq: Optional[LiquidationLevel]  # Ближайшая зона ликвидаций шортов
    bias: str  # "hunt_longs", "hunt_shorts", "neutral"


def estimate_liquidation_levels(
    current_price: float,
    recent_high: float,
    recent_low: float,
    funding_rate: Optional[float] = None,
    long_short_ratio: Optional[float] = None
) -> LiquidationAnalysis:
    """
    Оценивает уровни ликвидаций на основе:
    - Типичных плеч (10x, 25x, 50x, 100x)
    - Недавних экстремумов
    - Funding rate и Long/Short ratio
    
    Логика:
    - Если много лонгов (LS ratio > 1.5) — маркетмейкеры охотятся на лонги
    - Если много шортов (LS ratio < 0.7) — охотятся на шорты
    - Funding высокий положительный — лонги под давлением
    - Funding отрицательный — шорты под давлением
    
    Returns:
        LiquidationAnalysis с зонами ликвидаций
    """
    long_zones: List[LiquidationLevel] = []
    short_zones: List[LiquidationLevel] = []
    
    # Типичные уровни плеч и их расстояния до ликвидации
    # Для лонга с X плечом, ликвидация примерно на (100/X)% ниже entry
    # Для шорта — выше entry
    leverage_levels = [
        (100, 0.008),  # 100x → 0.8% до ликвидации
        (50, 0.018),   # 50x → 1.8%
        (25, 0.035),   # 25x → 3.5%
        (10, 0.085),   # 10x → 8.5%
    ]
    
    # Зоны ликвидаций лонгов (ниже текущей цены)
    for leverage, distance_pct in leverage_levels:
        liq_price = current_price * (1 - distance_pct)
        
        # Сила зоны зависит от популярности плеча
        if leverage == 50:
            strength = 8  # 50x очень популярно
        elif leverage == 25:
            strength = 6
        elif leverage == 100:
            strength = 5  # Дегены
        else:
            strength = 4
        
        # Усиливаем если близко к recent low
        if abs(liq_price - recent_low) / recent_low < 0.02:
            strength = min(10, strength + 2)
        
        long_zones.append(LiquidationLevel(
            price=round(liq_price, 8),
            amount_usd=0,  # Неизвестно без данных биржи
            type="longs",
            strength=strength
        ))
    
    # Зоны ликвидаций шортов (выше текущей цены)
    for leverage, distance_pct in leverage_levels:
        liq_price = current_price * (1 + distance_pct)
        
        if leverage == 50:
            strength = 8
        elif leverage == 25:
            strength = 6
        elif leverage == 100:
            strength = 5
        else:
            strength = 4
        
        if abs(liq_price - recent_high) / recent_high < 0.02:
            strength = min(10, strength + 2)
        
        short_zones.append(LiquidationLevel(
            price=round(liq_price, 8),
            amount_usd=0,
            type="shorts",
            strength=strength
        ))
    
    # Определяем bias на основе funding и L/S ratio
    bias = "neutral"
    
    if long_short_ratio is not None:
        if long_short_ratio > 1.5:
            bias = "hunt_longs"  # Слишком много лонгов — маркетмейкеры охотятся
        elif long_short_ratio < 0.7:
            bias = "hunt_shorts"
    
    if funding_rate is not None:
        if funding_rate > 0.0005:  # > 0.05%
            if bias != "hunt_shorts":
                bias = "hunt_longs"  # Высокий funding → давление на лонги
        elif funding_rate < -0.0003:
            if bias != "hunt_longs":
                bias = "hunt_shorts"
    
    # Сортируем по близости к цене
    long_zones.sort(key=lambda x: x.price, reverse=True)
    short_zones.sort(key=lambda x: x.price)
    
    return LiquidationAnalysis(
        long_liquidation_zones=long_zones,
        short_liquidation_zones=short_zones,
        nearest_long_liq=long_zones[0] if long_zones else None,
        nearest_short_liq=short_zones[0] if short_zones else None,
        bias=bias
    )


@dataclass
class VolumeProfile:
    """Результат Volume Profile анализа"""
    poc: float  # Point of Control - цена с максимальным объемом
    value_area_high: float  # Верхняя граница Value Area (70% объема)
    value_area_low: float  # Нижняя граница Value Area (70% объема)
    value_area_volume: float  # Объем в Value Area
    total_volume: float  # Общий объем


@dataclass
class PsychologicalLevels:
    """Психологические уровни (круглые числа)"""
    levels: List[float]  # Список психологических уровней
    nearest_above: Optional[float]  # Ближайший уровень выше текущей цены
    nearest_below: Optional[float]  # Ближайший уровень ниже текущей цены


def calculate_volume_profile(
    df: pd.DataFrame,
    num_bins: int = 50,
    lookback: Optional[int] = None
) -> Optional[VolumeProfile]:
    """
    Рассчитывает Volume Profile для определения POC и Value Area.
    
    Args:
        df: DataFrame с колонками high, low, close, volume
        num_bins: Количество ценовых уровней для анализа
        lookback: Сколько последних свечей использовать (None = все)
    
    Returns:
        VolumeProfile с POC и Value Area или None если недостаточно данных
    """
    if len(df) < 10:
        return None
    
    # Используем последние N свечей если указано
    data = df.tail(lookback) if lookback else df
    
    high = data["high"].max()
    low = data["low"].min()
    total_volume = data["volume"].sum()
    
    if total_volume == 0 or high <= low:
        return None
    
    # Создаем ценовые уровни (bins)
    price_levels = np.linspace(low, high, num_bins)
    volume_at_price = np.zeros(num_bins)
    
    # Распределяем объем по ценовым уровням
    for _, row in data.iterrows():
        candle_high = row["high"]
        candle_low = row["low"]
        candle_volume = row["volume"]
        
        # Находим какие bins покрывает эта свеча
        start_bin = np.searchsorted(price_levels, candle_low, side='left')
        end_bin = np.searchsorted(price_levels, candle_high, side='right')
        
        if start_bin < end_bin:
            # Распределяем объем равномерно по покрываемым bins
            bins_covered = end_bin - start_bin
            volume_per_bin = candle_volume / bins_covered if bins_covered > 0 else 0
            volume_at_price[start_bin:end_bin] += volume_per_bin
    
    # Находим POC (Point of Control) - цена с максимальным объемом
    poc_bin = np.argmax(volume_at_price)
    poc = float(price_levels[poc_bin])
    
    # Находим Value Area (70% объема)
    # Сортируем bins по объему и находим 70% объема
    sorted_indices = np.argsort(volume_at_price)[::-1]
    cumulative_volume = 0
    value_area_bins = []
    target_volume = total_volume * 0.70
    
    for idx in sorted_indices:
        cumulative_volume += volume_at_price[idx]
        value_area_bins.append(idx)
        if cumulative_volume >= target_volume:
            break
    
    if value_area_bins:
        value_area_indices = np.array(value_area_bins)
        value_area_prices = price_levels[value_area_indices]
        value_area_high = float(value_area_prices.max())
        value_area_low = float(value_area_prices.min())
        value_area_volume = float(cumulative_volume)
    else:
        value_area_high = poc
        value_area_low = poc
        value_area_volume = total_volume
    
    return VolumeProfile(
        poc=poc,
        value_area_high=value_area_high,
        value_area_low=value_area_low,
        value_area_volume=value_area_volume,
        total_volume=total_volume
    )


def find_psychological_levels(
    current_price: float,
    price_range: Tuple[float, float],
    step: Optional[float] = None
) -> PsychologicalLevels:
    """
    Находит психологические уровни (круглые числа) вокруг текущей цены.
    
    Args:
        current_price: Текущая цена
        price_range: (min_price, max_price) - диапазон для поиска
        step: Шаг для уровней (None = автоматический на основе цены)
    
    Returns:
        PsychologicalLevels с найденными уровнями
    """
    min_price, max_price = price_range
    
    # Определяем шаг на основе порядка величины цены
    if step is None:
        if current_price >= 1000:
            step = 100  # Для BTC: 95000, 96000, 97000...
        elif current_price >= 100:
            step = 10  # Для ETH: 2500, 2600, 2700...
        elif current_price >= 10:
            step = 1  # Для альтов: 25, 26, 27...
        elif current_price >= 1:
            step = 0.1  # Для дешевых альтов: 0.5, 0.6, 0.7...
        else:
            step = 0.01  # Для очень дешевых: 0.05, 0.06, 0.07...
    
    # Находим ближайший уровень ниже текущей цены
    level_below = (current_price // step) * step
    if level_below >= current_price:
        level_below -= step
    
    # Генерируем уровни в диапазоне
    levels = []
    start_level = max(level_below - step * 5, min_price)  # 5 уровней ниже
    end_level = min(level_below + step * 15, max_price)  # 15 уровней выше
    
    level = start_level
    while level <= end_level:
        if min_price <= level <= max_price:
            levels.append(round(level, 8))
        level += step
    
    # Находим ближайшие уровни
    levels_above = [l for l in levels if l > current_price]
    levels_below = [l for l in levels if l < current_price]
    
    nearest_above = min(levels_above) if levels_above else None
    nearest_below = max(levels_below) if levels_below else None
    
    return PsychologicalLevels(
        levels=levels,
        nearest_above=nearest_above,
        nearest_below=nearest_below
    )


def find_strong_support_resistance(
    df: pd.DataFrame,
    volume_profile: Optional[VolumeProfile] = None,
    psychological_levels: Optional[PsychologicalLevels] = None,
    window: int = 10,
    num_levels: int = 5
) -> List[Tuple[float, float]]:
    """
    Находит сильные уровни поддержки/сопротивления с учетом:
    - Множественных тестов
    - Volume Profile (POC, Value Area)
    - Психологических уровней
    
    Returns:
        Список (уровень, сила) где сила = количество тестов + бонусы
    """
    from src.indicators.tech import find_support_resistance_levels
    
    # Базовые уровни из локальных экстремумов
    base_levels = find_support_resistance_levels(df, window=window, num_levels=num_levels)
    
    # Подсчитываем тесты для каждого уровня
    level_strength: dict[float, float] = {}
    recent_df = df.tail(100)
    
    for level in base_levels:
        tests = 0
        for _, row in recent_df.iterrows():
            # Проверяем касания уровня (в пределах 0.5%)
            if abs(row["high"] - level) / level < 0.005 or abs(row["low"] - level) / level < 0.005:
                tests += 1
        
        if tests > 0:
            strength = tests
            # Бонус за множественные тесты
            if tests >= 3:
                strength *= 1.5
            if tests >= 5:
                strength *= 2.0
            level_strength[level] = strength
    
    # Добавляем Volume Profile уровни
    if volume_profile:
        vp_levels = [
            volume_profile.poc,
            volume_profile.value_area_high,
            volume_profile.value_area_low
        ]
        for level in vp_levels:
            if level not in level_strength:
                level_strength[level] = 2.0  # Базовая сила для VP уровней
            else:
                level_strength[level] *= 1.3  # Усиливаем если уже есть
    
    # Добавляем психологические уровни
    if psychological_levels:
        for level in psychological_levels.levels:
            if level not in level_strength:
                level_strength[level] = 1.5  # Базовая сила для психологических
            else:
                level_strength[level] *= 1.2  # Усиливаем если уже есть
    
    # Сортируем по силе и возвращаем топ уровни
    sorted_levels = sorted(level_strength.items(), key=lambda x: x[1], reverse=True)
    return sorted_levels[:num_levels * 2]  # Возвращаем больше уровней для выбора

