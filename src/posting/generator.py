from __future__ import annotations

from typing import List, Tuple
import pandas as pd


def analyze_trend(df: pd.DataFrame) -> str:
    """Определяет краткий тренд по EMA."""
    if "ema20" not in df.columns or "ema50" not in df.columns:
        return "флэт"
    
    last_close = df["close"].iloc[-1]
    ema20 = df["ema20"].iloc[-1]
    ema50 = df["ema50"].iloc[-1]
    ema200 = df["ema200"].iloc[-1] if "ema200" in df.columns else None
    
    if last_close > ema20 > ema50:
        return "восходящий тренд"
    elif last_close < ema20 < ema50:
        return "нисходящий тренд"
    else:
        return "боковое движение"


def get_rsi_signal(df: pd.DataFrame) -> str:
    """Возвращает сигнал RSI."""
    if "rsi" not in df.columns:
        return ""
    rsi = df["rsi"].iloc[-1]
    if rsi < 30:
        return "перепродан (RSI < 30)"
    elif rsi > 70:
        return "перекуплен (RSI > 70)"
    elif rsi < 40:
        return "слабость (RSI < 40)"
    elif rsi > 60:
        return "сила (RSI > 60)"
    else:
        return f"нейтрален (RSI {rsi:.1f})"


def find_support_resistance(df: pd.DataFrame, window: int = 20) -> Tuple[float, float]:
    """Находит ближайшие уровни поддержки/сопротивления по локальным экстремумам."""
    recent = df.tail(window)
    support = recent["low"].min()
    resistance = recent["high"].max()
    return support, resistance


def build_market_overview_caption(
    symbol: str,
    timeframe: str,
    df: pd.DataFrame,
    news_items: List[Tuple[str, str]]
) -> str:
    """Генерирует текст поста в стиле примера пользователя."""
    
    trend = analyze_trend(df)
    rsi_signal = get_rsi_signal(df)
    support, resistance = find_support_resistance(df)
    last_price = df["close"].iloc[-1]
    change_pct = ((df["close"].iloc[-1] - df["close"].iloc[-20]) / df["close"].iloc[-20]) * 100
    
    # Определяем эмодзи
    emoji = "📈" if change_pct > 0 else "📉"
    
    lines: List[str] = []
    lines.append(f"<b>{symbol} — обзор рынка</b> {emoji}")
    lines.append("")
    
    # Ключевые тезисы
    lines.append(f"— Цена: <b>{last_price:,.2f}</b> USDT ({change_pct:+.2f}% за 20 периодов)")
    lines.append(f"— Тренд: <i>{trend}</i>, {rsi_signal}")
    lines.append("")
    
    # Детали
    lines.append("<b>Детали:</b>")
    lines.append(f"• Поддержка: <b>{support:,.2f}</b> USDT")
    lines.append(f"• Сопротивление: <b>{resistance:,.2f}</b> USDT")
    
    # Простые сценарии
    lines.append("")
    lines.append("<b>Возможные сценарии:</b>")
    if "восходящий" in trend:
        lines.append(f"• <i>Базовый:</i> пробой {resistance:,.2f} USDT -&gt; продолжение роста к {resistance*1.02:,.2f} USDT")
        lines.append(f"• <i>Альтернативный:</i> откат к {support:,.2f} USDT, затем тест сопротивления")
    elif "нисходящий" in trend:
        lines.append(f"• <i>Базовый:</i> потеря {support:,.2f} USDT -&gt; снижение к {support*0.98:,.2f} USDT")
        lines.append(f"• <i>Альтернативный:</i> отскок от поддержки, коррекция к {resistance:,.2f} USDT")
    else:
        lines.append(f"• <i>Базовый:</i> консолидация в диапазоне {support:,.2f}-{resistance:,.2f} USDT")
        lines.append(f"• <i>Альтернативный:</i> пробой границ диапазона определит направление")
    
    # Что смотреть дальше
    lines.append("")
    lines.append(f"<b>Что смотреть дальше:</b> реакция на уровни {support:,.2f} и {resistance:,.2f}, объёмы при тестировании границ.")
    
    # Новости
    if news_items:
        lines.append("")
        lines.append("<b>Новости:</b>")
        for title, url in news_items[:2]:
            lines.append(f'• <a href="{url}">{title}</a>')
    
    return "\n".join(lines)

