from __future__ import annotations

import random
from typing import List, Tuple, Optional
import pandas as pd
import numpy as np


def _analyze_recent_movement(df: pd.DataFrame) -> dict:
    """Анализирует что произошло за последние 6-12 часов."""
    recent = df.tail(12)  # последние 12 часов
    
    high_6h = recent["high"].max()
    low_6h = recent["low"].min()
    open_6h = recent["open"].iloc[0]
    close_now = recent["close"].iloc[-1]
    
    range_pct = ((high_6h - low_6h) / low_6h) * 100
    change_pct = ((close_now - open_6h) / open_6h) * 100
    
    # Определяем характер движения
    volatility = "высокая" if range_pct > 3 else "умеренная" if range_pct > 1.5 else "низкая"
    direction = "рост" if change_pct > 1 else "падение" if change_pct < -1 else "флэт"
    
    # Проверяем объёмы
    avg_volume = df["volume"].mean()
    recent_volume = recent["volume"].mean()
    volume_spike = recent_volume > avg_volume * 1.5
    
    return {
        "high_6h": high_6h,
        "low_6h": low_6h,
        "current": close_now,
        "change_pct": change_pct,
        "volatility": volatility,
        "direction": direction,
        "volume_spike": volume_spike,
        "range_pct": range_pct
    }


def _find_relevant_levels(df: pd.DataFrame, sr_levels: List[float]) -> dict:
    """Находит АКТУАЛЬНЫЕ уровни, которые цена тестировала недавно."""
    current = df["close"].iloc[-1]
    recent = df.tail(20)
    
    # Ближайшие уровни сверху и снизу
    resistance = [l for l in sr_levels if l > current]
    support = [l for l in sr_levels if l < current]
    
    nearest_resistance = min(resistance) if resistance else None
    nearest_support = max(support) if support else None
    
    # Проверяем какие уровни тестировались за последние 20 свечей
    tested_levels = []
    for level in sr_levels:
        if any(abs(recent["high"] - level) / level < 0.005) or any(abs(recent["low"] - level) / level < 0.005):
            tested_levels.append(level)
    
    return {
        "nearest_resistance": nearest_resistance,
        "nearest_support": nearest_support,
        "tested_recently": tested_levels,
        "current": current
    }


def _check_news_relevance(news: List[Tuple[str, str]], symbol: str, movement: dict) -> Optional[Tuple[str, str]]:
    """Проверяет релевантность новости к текущему движению."""
    if not news:
        return None
    
    symbol_keywords = {
        "BTC": ["bitcoin", "btc"],
        "ETH": ["ethereum", "eth"],
        "SOL": ["solana", "sol"]
    }
    
    base = symbol.replace("USDT", "").replace("USDC", "")
    keywords = symbol_keywords.get(base, [base.lower()])
    
    # Фильтруем новости по релевантности
    for title, url in news[:3]:
        title_lower = title.lower()
        if any(kw in title_lower for kw in keywords):
            # Проверяем что новость может объяснить движение
            if abs(movement["change_pct"]) > 2 or movement["volume_spike"]:
                return (title, url)
    
    return None


def _generate_opening(symbol: str, movement: dict, levels: dict, news_context: Optional[str] = None) -> List[str]:
    """Генерирует вступление в одном из стилей."""
    lines = []
    base = symbol.replace("USDT", "")
    current = movement["current"]
    
    # Заголовок с эмодзи
    if movement["change_pct"] > 2:
        emoji = "🚀"
    elif movement["change_pct"] < -2:
        emoji = "📉"
    elif movement["volatility"] == "высокая":
        emoji = "⚡"
    else:
        emoji = "📊"
    
    lines.append(f"<b>{base}</b> {emoji}")
    lines.append("")
    
    # Стиль 1: Прямой технический (30%)
    if random.random() < 0.3:
        if news_context:
            lines.append(news_context)
        
        if movement["direction"] == "рост":
            lines.append(f"Цена выросла на {movement['change_pct']:.1f}% за последние часы, сейчас {current:,.0f}. Импульс пока держится.")
        elif movement["direction"] == "падение":
            lines.append(f"Откат на {abs(movement['change_pct']):.1f}%, торгуемся у {current:,.0f}. Смотрим на реакцию.")
        else:
            lines.append(f"Боковое движение в районе {current:,.0f}. Объёмы слабые, рынок выжидает.")
    
    # Стиль 2: Нарративный (40%)
    elif random.random() < 0.6:
        if news_context:
            lines.append(news_context)
        
        phrases = [
            f"За последние часы {base} сходил к {movement['low_6h']:,.0f}, потом развернулся. Сейчас около {current:,.0f}.",
            f"Неплохое движение. После теста {movement['low_6h']:,.0f} цена пошла выше, закрепились у {current:,.0f}.",
            f"Классика: пробили {levels['nearest_support']:,.0f} if levels['nearest_support'] else movement['low_6h'], собрали ликвидность, теперь {current:,.0f}.",
            f"Цена болтается между {movement['low_6h']:,.0f} и {movement['high_6h']:,.0f}. Сейчас {current:,.0f}, ждём пробоя.",
        ]
        lines.append(random.choice(phrases))
    
    # Стиль 3: Ироничный (30%)
    else:
        if movement["direction"] == "рост":
            phrases = [
                f"Решили что упали достаточно. Отскочили от {movement['low_6h']:,.0f}, сейчас {current:,.0f}.",
                f"Шорты ликвидировали, лонги радуются. Цена у {current:,.0f}, импульс вверх.",
                f"Рынок передумал падать. После {movement['low_6h']:,.0f} развернулись, теперь {current:,.0f}.",
            ]
        elif movement["direction"] == "падение":
            phrases = [
                f"Отдали всё что набрали. С {movement['high_6h']:,.0f} скатились к {current:,.0f}.",
                f"Быки сдулись. Потеряли {movement['high_6h']:,.0f}, консолидируемся у {current:,.0f}.",
                f"Классический слив. Были {movement['high_6h']:,.0f}, стали {current:,.0f}. Объёмы при этом слабые.",
            ]
        else:
            phrases = [
                f"Скучно. Цена в диапазоне {movement['low_6h']:,.0f}–{movement['high_6h']:,.0f} уже N часов.",
                f"Флэт как он есть. Болтаемся у {current:,.0f}, ждём катализатора.",
                f"Рынок спит. Диапазон {movement['low_6h']:,.0f}–{movement['high_6h']:,.0f}, объёмы нулевые.",
            ]
        
        if news_context:
            lines.append(news_context)
        lines.append(random.choice(phrases))
    
    return lines


def _generate_analysis(movement: dict, levels: dict, df: pd.DataFrame) -> List[str]:
    """Генерирует техническую часть анализа."""
    lines = []
    lines.append("")
    
    rsi = df["rsi"].iloc[-1] if "rsi" in df.columns else 50
    ema20 = df["ema20"].iloc[-1] if "ema20" in df.columns else movement["current"]
    ema50 = df["ema50"].iloc[-1] if "ema50" in df.columns else movement["current"]
    current = movement["current"]
    
    # RSI с контекстом
    if rsi < 30:
        rsi_text = f"RSI на {rsi:.0f} — перепродано, но может ещё ниже."
    elif rsi > 70:
        rsi_text = f"RSI {rsi:.0f}, перекуплено. Хотя это не мешает расти дальше."
    elif rsi < 40:
        rsi_text = f"RSI {rsi:.0f}, слабость видна. Продавцы контролируют."
    elif rsi > 60:
        rsi_text = f"RSI {rsi:.0f}, покупатели сильнее."
    else:
        rsi_text = f"RSI в нейтралке ({rsi:.0f}), особо не помогает."
    
    lines.append(rsi_text)
    
    # Уровни с контекстом
    if levels["nearest_resistance"] and levels["nearest_support"]:
        dist_to_res = ((levels["nearest_resistance"] - current) / current) * 100
        dist_to_sup = ((current - levels["nearest_support"]) / current) * 100
        
        if dist_to_res < 1:
            lines.append(f"Почти у сопротивления {levels['nearest_resistance']:,.0f}. Пробьём — хорошо, отобьёмся — откат.")
        elif dist_to_sup < 1:
            lines.append(f"Тестируем поддержку {levels['nearest_support']:,.0f}. Удержимся — отскок, потеряем — ниже.")
        else:
            lines.append(f"Между уровнями {levels['nearest_support']:,.0f} и {levels['nearest_resistance']:,.0f}.")
    
    return lines


def _generate_outlook(movement: dict, levels: dict) -> List[str]:
    """Генерирует выводы без шаблонов."""
    lines = []
    lines.append("")
    
    current = movement["current"]
    
    if movement["direction"] == "рост":
        outlooks = [
            f"Если закрепимся выше {levels['nearest_resistance']:,.0f}, можно ждать продолжения роста." if levels['nearest_resistance'] else "Импульс вверх держится, но без подтверждения объёмами рискованно.",
            f"Смотрим на {levels['nearest_resistance']:,.0f}. Пробьём с объёмом — хорошая точка входа." if levels['nearest_resistance'] else "Пока растём, но осторожно — коррекция может быть резкой.",
            f"Вероятно увидим тест {levels['nearest_resistance']:,.0f}. Там решится продолжение." if levels['nearest_resistance'] else "Краткосрочно оптимистично, но без явных целей."
        ]
    elif movement["direction"] == "падение":
        outlooks = [
            f"Пока держимся выше {levels['nearest_support']:,.0f}, можно ждать отскока." if levels['nearest_support'] else "Падение без явных остановок. Жду стабилизации.",
            f"Следующая зона {levels['nearest_support']:,.0f}. Там можно искать лонги, если будет реакция." if levels['nearest_support'] else "Коррекция идёт, дно пока не ясно.",
            f"Потеря {levels['nearest_support']:,.0f} откроет путь ниже. Пока наблюдаю." if levels['nearest_support'] else "Слабость видна, но без паники — это может быть здоровая коррекция."
        ]
    else:
        outlooks = [
            f"Жду выхода из диапазона {movement['low_6h']:,.0f}–{movement['high_6h']:,.0f}. Там будет движение.",
            "Боковик — время для терпения. Лучше дождаться явного тренда.",
            f"Пока смысла входить нет. Наблюдаю за объёмами и пробоем границ."
        ]
    
    lines.append(random.choice(outlooks))
    
    return lines


def analyze_market_narrative(
    symbol: str,
    df: pd.DataFrame,
    sr_levels: List[float],
    news: List[Tuple[str, str]]
) -> str:
    """
    Генерирует живой, осмысленный анализ с реальным контекстом.
    Каждый раз немного разный стиль.
    """
    
    # Анализируем что произошло
    movement = _analyze_recent_movement(df)
    levels = _find_relevant_levels(df, sr_levels)
    
    # Проверяем релевантность новости
    relevant_news = _check_news_relevance(news, symbol, movement)
    news_context = None
    if relevant_news:
        title, url = relevant_news
        # Интегрируем органично
        if "sec" in title.lower() or "etf" in title.lower():
            news_context = f"На фоне новости про {title[:50]}..."
        elif "china" in title.lower() or "regulation" in title.lower():
            news_context = f"После выхода <a href='{url}'>{title[:60]}</a> рынок отреагировал."
        else:
            news_context = f"Вчера вышло: <a href='{url}'>{title[:70]}</a>."
    
    # Собираем пост
    lines = []
    
    # Вступление (разные стили)
    lines.extend(_generate_opening(symbol, movement, levels, news_context))
    
    # Технический анализ
    lines.extend(_generate_analysis(movement, levels, df))
    
    # Выводы
    lines.extend(_generate_outlook(movement, levels))
    
    return "\n".join(lines)
