from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Dict, List

from src.config import Config
from src.data.exchanges import fetch_ohlcv, select_top_altcoins
from src.charts.plot_pro import render_pro_chart
from src.charts.tv_lightweight import render_tv_png_async
from src.charts.plot import ohlcv_to_dataframe
from src.indicators.tech import add_indicators, find_support_resistance_levels
from src.news.telegram_parser import (
    fetch_multi_source_news,
    filter_relevant_news,
    create_news_summary,
)
from src.posting.deep_analysis import DeepAnalyzer, analysis_to_facts
from src.posting.professional_text import generate_coin_text
from src.posting.llm_bridge import generate_with_llm


async def generate_coin_analysis(cfg: Config, symbol: str) -> Dict:
    """
    Генерирует профессиональный анализ по конкретной монете:
    - Глубокий multi-timeframe анализ
    - Smart Money индикаторы
    - Volume Profile
    - Структура рынка
    - Релевантные новости
    
    Возвращает: {"text": str, "charts": List[str], "error": str | None}
    """
    try:
        logging.info(f"Генерация анализа для {symbol}...")
        
        # 1. Глубокий анализ через DeepAnalyzer
        analyzer = DeepAnalyzer(exchanges_priority=cfg.markets.exchanges_priority)
        try:
            analysis_result = await analyzer.analyze(symbol, primary_tf="1h")
        finally:
            await analyzer.close()
        
        if not analysis_result:
            return {
                "text": "",
                "charts": [],
                "error": f"Не удалось получить данные для {symbol}. Проверьте правильность символа."
            }
        
        # 2. Получаем новости
        base_symbol = symbol.replace("USDT", "").replace("USDC", "").lower()
        all_news = fetch_multi_source_news(
            limit=10,
            channels=["crypto_hd"],
            rss_urls=[
                "https://cointelegraph.com/rss",
                "https://cryptopanic.com/news/rss/",
            ]
        )
        
        # Фильтруем релевантные
        news_tuples = [(n[0], n[1]) for n in all_news]  # (title, link)
        relevant = filter_relevant_news(
            news_tuples,
            keywords=[base_symbol, "bitcoin", "btc", "crypto", "market", symbol.lower()],
            exclude_keywords=["sponsored", "advertisement"]
        )
        
        # Создаём структурированные новости
        news_items = []
        for title, link in relevant[:3]:
            news_items.append(create_news_summary(title, link))
        
        # 3. Генерируем графики
        charts = await _generate_charts(cfg, symbol, analysis_result)
        
        # 4. Генерируем текст
        # Сначала пробуем LLM
        facts = analysis_to_facts(analysis_result, news_items)
        text = generate_with_llm(facts, persona_hint="trader")
        
        if not text:
            # Fallback на профессиональный шаблон
            logging.warning(f"LLM недоступен, используем fallback для {symbol}")
            text = generate_coin_text(analysis_result, news_items)
        
        # Добавляем заголовок если его нет
        base = symbol.replace("USDT", "").replace("USDC", "")
        if not text.startswith(f"<b>{base}") and not text.startswith(f"{base}"):
            text = f"<b>{base} 📊</b>\n\n{text}"
        
        return {
            "text": text,
            "charts": charts,
            "error": None
        }
        
    except Exception as e:
        logging.error(f"Ошибка в generate_coin_analysis: {e}", exc_info=True)
        return {"text": "", "charts": [], "error": str(e)}


async def _generate_charts(cfg: Config, symbol: str, analysis) -> List[str]:
    """Генерирует графики для анализа."""
    charts = []
    out_dir = os.path.join("out", "charts")
    os.makedirs(out_dir, exist_ok=True)
    timestamp = int(datetime.now().timestamp())
    
    # Определяем таймфреймы для графиков
    is_major = symbol in ["BTCUSDT", "ETHUSDT"]
    
    if is_major:
        timeframes = [("4H", "4h", 100)]
    else:
        timeframes = [("1H", "1h", 100)]
    
    # Добавляем второй график если есть данные
    if "4h" in analysis.tf_analysis and not is_major:
        timeframes.append(("4H", "4h", 80))
    
    for tf_label, tf_exchange, limit in timeframes[:2]:  # Максимум 2 графика
        try:
            ohlcv = await fetch_ohlcv("bybit", symbol, tf_exchange, limit + 50)
            if not ohlcv:
                ohlcv = await fetch_ohlcv("mexc", symbol, tf_exchange, limit + 50)
            
            if ohlcv and len(ohlcv) >= 50:
                df = ohlcv_to_dataframe(ohlcv)
                df = add_indicators(df)
                
                # Берём уровни из анализа
                sr_levels = []
                if tf_exchange in analysis.tf_analysis:
                    sr_levels = analysis.tf_analysis[tf_exchange].key_levels[:5]
                if not sr_levels:
                    sr_levels = find_support_resistance_levels(df, window=10, num_levels=3)
                
                title = f"{symbol} — {tf_label}"
                chart_path = os.path.join(out_dir, f"{symbol.lower()}_{tf_label}_{timestamp}.png")
                
                if getattr(cfg.charts, "renderer", "png_plot") == "tv_lightweight":
                    await render_tv_png_async(
                        df.tail(limit), title,
                        cfg.charts.width, cfg.charts.height,
                        chart_path, sr_levels
                    )
                else:
                    render_pro_chart(df.tail(limit), title, chart_path, sr_levels)
                
                charts.append(chart_path)
                logging.info(f"График {symbol} ({tf_label}) создан: {chart_path}")
        except Exception as e:
            logging.warning(f"Не удалось создать график {symbol} ({tf_label}): {e}")
    
    return charts


async def find_trending_coin(cfg: Config) -> Dict:
    """
    Находит монету с наибольшим ростом за последние 6-12 часов.
    
    Возвращает: {"symbol": str, "growth_pct": float, "error": str | None}
    """
    try:
        logging.info("Поиск растущей монеты...")
        
        # 1. Получаем список топ-альтов
        alts = await select_top_altcoins(
            exchange_order=cfg.markets.exchanges_priority,
            max_count=20,
            min_volume_usdt_24h=cfg.markets.alt_min_volume_usdt_24h,
            min_price_usdt=cfg.markets.alt_min_price_usdt
        )
        
        if not alts:
            return {
                "symbol": "",
                "growth_pct": 0,
                "error": "Не удалось получить список альткоинов"
            }
        
        # 2. Анализируем изменение за последние 6-12 часов
        candidates = []
        
        for symbol in alts:
            try:
                ohlcv = await fetch_ohlcv("bybit", symbol, "1h", 24)
                if not ohlcv:
                    ohlcv = await fetch_ohlcv("mexc", symbol, "1h", 24)
                
                if not ohlcv or len(ohlcv) < 12:
                    continue
                
                df = ohlcv_to_dataframe(ohlcv)
                
                # Считаем изменение за последние 6 часов
                current = df["close"].iloc[-1]
                six_hours_ago = df["close"].iloc[-6] if len(df) >= 6 else df["close"].iloc[0]
                
                growth_pct = ((current - six_hours_ago) / six_hours_ago) * 100
                
                # Проверяем объём (не хотим мусор с низкой ликвидностью)
                avg_volume = df["volume"].mean()
                
                # Добавляем только если рост > 2% и нормальный объём
                if growth_pct > 2 and avg_volume > 0:
                    candidates.append({
                        "symbol": symbol,
                        "growth_pct": growth_pct,
                        "volume": avg_volume
                    })
                
            except Exception as e:
                logging.warning(f"Ошибка при анализе {symbol}: {e}")
                continue
        
        # 3. Выбираем лучшую (по росту, но с учётом объёма)
        if not candidates:
            return {
                "symbol": "",
                "growth_pct": 0,
                "error": "Не нашлось монет с ростом >2% за последние 6 часов"
            }
        
        # Сортируем по росту
        candidates.sort(key=lambda x: x["growth_pct"], reverse=True)
        winner = candidates[0]
        
        logging.info(f"Найдена растущая монета: {winner['symbol']} (+{winner['growth_pct']:.1f}%)")
        
        return {
            "symbol": winner["symbol"],
            "growth_pct": winner["growth_pct"],
            "error": None
        }
        
    except Exception as e:
        logging.error(f"Ошибка в find_trending_coin: {e}", exc_info=True)
        return {"symbol": "", "growth_pct": 0, "error": str(e)}
