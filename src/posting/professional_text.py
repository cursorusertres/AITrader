"""
Профессиональные шаблоны текстов для fallback (когда LLM недоступен).

Глубокий анализ с сценариями развития.
НЕ содержит рекомендаций по входу!
"""
from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional

from src.posting.deep_analysis import DeepAnalysisResult
from src.news.telegram_parser import normalize_url


def generate_coin_text(result: DeepAnalysisResult, news: List[dict] = None) -> str:
    """
    Генерирует глубокий анализ монеты с сценариями.
    """
    symbol = result.symbol.replace("USDT", "").replace("USDC", "")
    price = result.current_price
    change_24h = result.change_24h
    
    lines = []
    
    # Заголовок
    emoji = "📈" if change_24h > 1 else "📉" if change_24h < -1 else "📊"
    lines.append(f"<b>#{symbol} {emoji}</b>")
    lines.append("")
    
    # === Контекст ===
    price_str = _format_price(price)
    struct = result.structure
    
    # Где находимся в диапазоне
    mid = (struct.range_high + struct.range_low) / 2
    if price > mid * 1.02:
        position_desc = "в верхней части диапазона, тестируем сопротивление"
    elif price < mid * 0.98:
        position_desc = "в нижней части, около поддержки"
    else:
        position_desc = "в середине диапазона, зона неопределённости"
    
    lines.append(f"Цена <b>{price_str}$</b> ({change_24h:+.1f}% за сутки). Находимся {position_desc}.")
    
    # === Ключевые уровни с объяснением ===
    support_str = _format_price(struct.nearest_support)
    resist_str = _format_price(struct.nearest_resistance)
    
    lines.append("")
    lines.append(f"<b>Ключевые уровни:</b>")
    
    # Объяснение значимости уровней
    if struct.distance_to_resistance_pct < 2:
        lines.append(f"• Сопротивление <b>{resist_str}$</b> — тестируем прямо сейчас. Пробой откроет дорогу выше.")
    else:
        lines.append(f"• Сопротивление <b>{resist_str}$</b> — ближайшая цель для роста.")
    
    if struct.distance_to_support_pct < 2:
        lines.append(f"• Поддержка <b>{support_str}$</b> — тестируем снизу. Важно удержать.")
    else:
        lines.append(f"• Поддержка <b>{support_str}$</b> — зона интереса покупателей.")
    
    if struct.poc:
        poc_str = _format_price(struct.poc)
        lines.append(f"• POC (Point of Control): <b>{poc_str}$</b> — здесь максимальный объём торгов.")
    
    # === Smart Money анализ ===
    if result.smart_money:
        sm = result.smart_money
        lines.append("")
        lines.append("<b>Smart Money:</b>")
        
        # OI анализ
        if sm.oi_trend == "increasing":
            lines.append(f"• Open Interest растёт ({sm.oi_change_pct:+.1f}%) — новые позиции открываются, движение может усилиться.")
        elif sm.oi_trend == "decreasing":
            lines.append(f"• OI падает ({sm.oi_change_pct:+.1f}%) — позиции закрываются, возможно затухание тренда.")
        else:
            lines.append("• OI стабилен — крупные игроки выжидают.")
        
        # Funding
        if sm.funding_sentiment == "bullish_crowded":
            lines.append("• Funding высокий — много лонгов, <i>осторожно с покупками на хаях</i>.")
        elif sm.funding_sentiment == "bearish_crowded":
            lines.append("• Funding отрицательный — много шортов, возможен шорт-сквиз.")
        
        # LS ratio
        if sm.ls_sentiment == "longs_dominant":
            lines.append(f"• L/S ratio {sm.long_short_ratio:.2f} — преобладают лонги.")
        elif sm.ls_sentiment == "shorts_dominant":
            lines.append(f"• L/S ratio {sm.long_short_ratio:.2f} — преобладают шорты.")
    
    # === MTF консенсус ===
    lines.append("")
    if result.mtf_consensus == "bullish" and result.mtf_alignment > 70:
        lines.append("📈 <b>Таймфреймы согласованы</b> — бычий настрой на всех уровнях.")
    elif result.mtf_consensus == "bearish" and result.mtf_alignment > 70:
        lines.append("📉 <b>Таймфреймы согласованы</b> — медвежье давление на всех уровнях.")
    else:
        lines.append("⚖️ Таймфреймы дают <b>смешанные сигналы</b> — нужно дождаться ясности.")
    
    # === Сценарии ===
    lines.append("")
    lines.append("<b>Сценарии развития:</b>")
    
    if result.scenarios.get("bullish"):
        lines.append(f"🟢 <i>Бычий:</i> {result.scenarios['bullish']}")
    else:
        lines.append(f"🟢 <i>Бычий:</i> пробой {resist_str}$ откроет движение к {_format_price(struct.psychological_level_above or struct.nearest_resistance * 1.02)}$")
    
    if result.scenarios.get("bearish"):
        lines.append(f"🔴 <i>Медвежий:</i> {result.scenarios['bearish']}")
    else:
        lines.append(f"🔴 <i>Медвежий:</i> потеря {support_str}$ отправит к {_format_price(struct.psychological_level_below or struct.nearest_support * 0.98)}$")
    
    # === Новости ===
    if news and len(news) > 0:
        n = news[0]
        link = normalize_url(n.get("link", ""))
        if link:
            lines.append("")
            lines.append(f"📰 В новостях: <a href='{link}'>интересное</a> — следим за реакцией рынка.")
    
    # === Вывод ===
    lines.append("")
    
    # RSI комментарий
    for tf in ["4h", "1h"]:
        if tf in result.tf_analysis:
            rsi = result.tf_analysis[tf].rsi
            if rsi > 70:
                lines.append(f"⚠️ RSI {tf.upper()} в зоне перекупленности ({rsi:.0f}) — возможна коррекция.")
                break
            elif rsi < 30:
                lines.append(f"💡 RSI {tf.upper()} перепродан ({rsi:.0f}) — потенциал для отскока.")
                break
    
    lines.append("Буду следить за реакцией на ключевых уровнях. Пишите если нужен детальный разбор! 📊")
    
    return "\n".join(lines)


def generate_market_overview_text(
    btc_result: DeepAnalysisResult,
    eth_result: Optional[DeepAnalysisResult],
    alts_summary: List[Dict],
    news: List[dict] = None,
) -> str:
    """
    Генерирует глубокий обзор рынка с анализом.
    """
    now = datetime.now()
    date_str = now.strftime("%d.%m.%Y")
    hour = now.hour
    
    # Приветствие по времени суток
    if 5 <= hour < 12:
        greeting = "Доброе утро! Смотрю что происходит на рынке."
    elif 12 <= hour < 18:
        greeting = "Дневной обзор. Что у нас тут?"
    else:
        greeting = "Вечерний обзор. Подводим итоги дня."
    
    lines = [f"📊 <b>Обзор рынка — {date_str}</b>"]
    lines.append("")
    lines.append(greeting)
    lines.append("")
    
    # === BTC глубокий анализ ===
    btc = btc_result
    btc_price = _format_price(btc.current_price)
    btc_change = btc.change_24h
    
    lines.append(f"<b>#BTC</b> — <b>{btc_price}$</b> ({btc_change:+.1f}%)")
    lines.append("")
    
    # Контекст
    btc_s = _format_price(btc.structure.nearest_support)
    btc_r = _format_price(btc.structure.nearest_resistance)
    
    mid = (btc.structure.range_high + btc.structure.range_low) / 2
    if btc.current_price > mid:
        lines.append(f"Торгуемся в верхней части диапазона, подходим к сопротивлению <b>{btc_r}$</b>.")
    else:
        lines.append(f"Держимся в нижней части диапазона, поддержка на <b>{btc_s}$</b>.")
    
    # Smart Money
    if btc.smart_money:
        sm = btc.smart_money
        if sm.oi_trend == "increasing":
            lines.append("OI растёт — крупные игроки набирают позиции.")
        elif sm.oi_trend == "decreasing":
            lines.append("OI снижается — происходит разгрузка позиций.")
        
        if sm.funding_sentiment == "bullish_crowded":
            lines.append("<i>Осторожно: funding высокий, много лонгов.</i>")
        elif sm.funding_sentiment == "bearish_crowded":
            lines.append("<i>Интересно: funding отрицательный, шорты преобладают.</i>")
    
    # Сценарии BTC
    lines.append("")
    if btc.scenarios.get("bullish"):
        lines.append(f"🟢 {btc.scenarios['bullish']}")
    if btc.scenarios.get("bearish"):
        lines.append(f"🔴 {btc.scenarios['bearish']}")
    
    # === ETH ===
    if eth_result:
        eth = eth_result
        eth_price = _format_price(eth.current_price)
        eth_change = eth.change_24h
        
        lines.append("")
        lines.append(f"<b>#ETH</b> — <b>{eth_price}$</b> ({eth_change:+.1f}%)")
        
        # Сравнение с BTC
        if abs(eth_change - btc_change) < 1:
            lines.append("Движется синхронно с битком.")
        elif eth_change > btc_change + 2:
            lines.append("Опережает BTC — альты показывают силу.")
        elif eth_change < btc_change - 2:
            lines.append("Отстаёт от BTC — доминация битка растёт.")
        
        if eth.mtf_consensus == "bullish":
            lines.append("Структура бычья, смотрю продолжение вверх.")
        elif eth.mtf_consensus == "bearish":
            lines.append("Структура под давлением.")
    
    # === Альты ===
    if alts_summary:
        lines.append("")
        lines.append("<b>Альты:</b>")
        for alt in alts_summary[:3]:
            symbol = alt.get("symbol", "").replace("USDT", "")
            change = alt.get("change_24h", 0)
            if abs(change) > 3:
                emoji = "🚀" if change > 0 else "📉"
                lines.append(f"{emoji} {symbol}: {change:+.1f}%")
    
    # === Общее настроение ===
    lines.append("")
    if btc.mtf_consensus == "bullish" and (not eth_result or eth_result.mtf_consensus == "bullish"):
        lines.append("💪 Общее настроение позитивное. Покупатели контролируют ситуацию.")
    elif btc.mtf_consensus == "bearish":
        lines.append("⚠️ Настроение осторожное. Продавцы давят.")
    else:
        lines.append("⚖️ Рынок в неопределённости. Жду триггер для движения.")
    
    # === Новости ===
    if news and len(news) > 0:
        n = news[0]
        link = normalize_url(n.get("link", ""))
        if link:
            lines.append("")
            lines.append(f"📰 <a href='{link}'>В новостях</a> — следим за влиянием на рынок.")
    
    # === Вывод ===
    lines.append("")
    lines.append("Буду обновлять при значимых изменениях. Всем профита! 🔥")
    
    return "\n".join(lines)


def generate_news_digest_text(news_items: List[dict]) -> str:
    """
    Генерирует новостной дайджест с анализом влияния.
    """
    now = datetime.now()
    hour = now.hour
    
    if 5 <= hour < 12:
        greeting = "Утренние новости. Что важного?"
    elif 12 <= hour < 18:
        greeting = "Дневной дайджест новостей."
    else:
        greeting = "Вечерние новости. Что произошло за день?"
    
    lines = ["📰 <b>Новости</b>"]
    lines.append("")
    lines.append(greeting)
    lines.append("")
    
    if not news_items:
        lines.append("Особо ничего важного не вышло. Новостной фон спокойный.")
        lines.append("")
        lines.append("Продолжаю следить.")
        return "\n".join(lines)
    
    # Основные новости с анализом
    for i, item in enumerate(news_items[:4]):
        title = item.get("title", item.get("short_title", ""))
        link = normalize_url(item.get("link", ""))
        category = item.get("category", "general")
        impact = item.get("impact", "")
        
        if not title:
            continue
        
        short_title = title[:70] + "..." if len(title) > 70 else title
        
        if link:
            lines.append(f"<a href='{link}'>{short_title}</a>")
            
            # Добавляем анализ влияния
            if category == "regulation":
                lines.append("<i>→ Регуляторные новости создают неопределённость</i>")
            elif category == "bullish":
                lines.append("<i>→ Позитивный сигнал для рынка</i>")
            elif category == "bearish":
                lines.append("<i>→ Может оказать давление на цены</i>")
            elif category == "institutional":
                lines.append("<i>→ Институционалы проявляют интерес</i>")
            
            lines.append("")
    
    lines.append("Слежу за развитием событий. 📊")
    
    return "\n".join(lines)


def _format_price(price: float) -> str:
    """Форматирует цену в читаемый вид."""
    if price >= 10000:
        return f"{price:,.0f}"
    elif price >= 100:
        return f"{price:,.1f}"
    elif price >= 1:
        return f"{price:.2f}"
    elif price >= 0.01:
        return f"{price:.4f}"
    else:
        return f"{price:.6f}"
