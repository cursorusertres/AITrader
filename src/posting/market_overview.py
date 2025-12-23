from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Dict, List

from src.config import Config
from src.data.exchanges import fetch_ohlcv
from src.charts.plot_pro import render_pro_chart
from src.charts.tv_lightweight import render_tv_png_async
from src.charts.plot import ohlcv_to_dataframe
from src.indicators.tech import add_indicators, find_support_resistance_levels
from src.selection.assets import build_watchlist
from src.news.telegram_parser import fetch_multi_source_news, create_news_summary
from src.posting.deep_analysis import DeepAnalyzer, analysis_to_facts
from src.posting.professional_text import generate_market_overview_text
from src.posting.llm_bridge import generate_with_llm


async def generate_market_overview(cfg: Config) -> Dict:
    """
    Генерирует профессиональный обзор рынка:
    - Глубокий анализ BTC и ETH
    - Краткий обзор топ-альтов
    - Актуальные новости из нескольких источников
    - Графики BTC и ETH
    
    Возвращает: {"text": str, "charts": List[str], "error": str | None}
    """
    try:
        logging.info("Генерация общей картины рынка...")
        
        # 1. Глубокий анализ BTC
        analyzer = DeepAnalyzer(exchanges_priority=cfg.markets.exchanges_priority)
        try:
            btc_result = await analyzer.analyze("BTCUSDT", primary_tf="4h")
            eth_result = await analyzer.analyze("ETHUSDT", primary_tf="4h")
        finally:
            await analyzer.close()
        
        if not btc_result:
            return {"text": "", "charts": [], "error": "Не удалось получить данные по BTC"}
        
        # 2. Получаем топ-альты и их изменения (без стейблов!)
        from src.selection.assets import is_stablecoin
        watchlist = await build_watchlist(cfg)
        alts = [
            s for s in watchlist 
            if s not in ["BTCUSDT", "ETHUSDT"] and not is_stablecoin(s)
        ][:5]
        
        alts_summary = []
        for symbol in alts[:3]:
            try:
                ohlcv = await fetch_ohlcv("bybit", symbol, "1h", 24)
                if not ohlcv:
                    ohlcv = await fetch_ohlcv("mexc", symbol, "1h", 24)
                
                if ohlcv and len(ohlcv) >= 24:
                    df = ohlcv_to_dataframe(ohlcv)
                    current = float(df["close"].iloc[-1])
                    day_ago = float(df["close"].iloc[-24])
                    change_24h = ((current - day_ago) / day_ago) * 100
                    
                    alts_summary.append({
                        "symbol": symbol,
                        "change_24h": change_24h,
                        "current": current
                    })
            except Exception as e:
                logging.warning(f"Ошибка при анализе {symbol}: {e}")
        
        # 3. Получаем новости из всех источников
        all_news = fetch_multi_source_news(
            limit=10,
            channels=["crypto_hd"],
            rss_urls=[
                "https://cointelegraph.com/rss",
                "https://cryptopanic.com/news/rss/",
                "https://www.coindesk.com/arc/outboundfeeds/rss/",
            ]
        )
        
        # Создаём структурированные новости
        news_items = []
        for title, link, source, dt in all_news[:5]:
            item = create_news_summary(title, link)
            item["source"] = source
            item["datetime"] = dt
            news_items.append(item)
        
        # 4. Генерируем графики
        charts = await _generate_overview_charts(cfg, btc_result, eth_result)
        
        # 5. Генерируем текст
        # Пробуем LLM
        facts = _build_overview_facts(btc_result, eth_result, alts_summary, news_items)
        text = generate_with_llm(facts, persona_hint="analyst")
        
        if not text:
            # Fallback
            logging.warning("LLM недоступен, используем fallback для обзора рынка")
            text = generate_market_overview_text(btc_result, eth_result, alts_summary, news_items)
        
        return {
            "text": text,
            "charts": charts,
            "error": None
        }
        
    except Exception as e:
        logging.error(f"Ошибка в generate_market_overview: {e}", exc_info=True)
        return {"text": "", "charts": [], "error": str(e)}


def _build_overview_facts(btc_result, eth_result, alts_summary, news_items) -> Dict:
    """Собирает факты для LLM."""
    facts = {
        "kind": "market_overview",
        "timestamp": datetime.now().isoformat(),
        
        "btc": {
            "price": round(btc_result.current_price, 0),
            "change_24h": round(btc_result.change_24h, 1),
            "range": f"{btc_result.structure.range_low:.0f}-{btc_result.structure.range_high:.0f}",
            "support": round(btc_result.structure.nearest_support, 0),
            "resistance": round(btc_result.structure.nearest_resistance, 0),
            "trend": btc_result.mtf_consensus,
            "volatility": btc_result.volatility,
        }
    }
    
    if eth_result:
        facts["eth"] = {
            "price": round(eth_result.current_price, 0),
            "change_24h": round(eth_result.change_24h, 1),
            "trend": eth_result.mtf_consensus,
        }
    
    if alts_summary:
        facts["alts"] = [
            {
                "symbol": a["symbol"].replace("USDT", ""),
                "change_24h": round(a["change_24h"], 1),
            }
            for a in alts_summary[:3]
        ]
    
    if news_items:
        facts["news"] = [
            {
                "title": n.get("short_title", n.get("title", ""))[:80],
                "link": n.get("link", ""),
                "source": n.get("source", ""),
            }
            for n in news_items[:3]
        ]
    
    # Smart Money по BTC
    if btc_result.smart_money:
        sm = btc_result.smart_money
        facts["btc"]["smart_money"] = {
            "oi_trend": sm.oi_trend,
            "funding_sentiment": sm.funding_sentiment,
        }
    
    # Наблюдения
    facts["observations"] = btc_result.key_observations[:5]
    
    return facts


async def _generate_overview_charts(cfg: Config, btc_result, eth_result) -> List[str]:
    """Генерирует графики для обзора рынка."""
    charts = []
    out_dir = os.path.join("out", "charts")
    os.makedirs(out_dir, exist_ok=True)
    timestamp = int(datetime.now().timestamp())
    
    # График BTC (4H)
    try:
        btc_ohlcv = await fetch_ohlcv("bybit", "BTCUSDT", "4h", 150)
        if not btc_ohlcv:
            btc_ohlcv = await fetch_ohlcv("mexc", "BTCUSDT", "4h", 150)
        
        if btc_ohlcv and len(btc_ohlcv) >= 50:
            btc_df = ohlcv_to_dataframe(btc_ohlcv)
            btc_df = add_indicators(btc_df)
            
            # Берём уровни из анализа
            btc_sr = []
            if btc_result and "4h" in btc_result.tf_analysis:
                btc_sr = btc_result.tf_analysis["4h"].key_levels[:5]
            if not btc_sr:
                btc_sr = find_support_resistance_levels(btc_df, window=10, num_levels=3)
            
            btc_chart_path = os.path.join(out_dir, f"btc_overview_{timestamp}.png")
            
            if getattr(cfg.charts, "renderer", "png_plot") == "tv_lightweight":
                await render_tv_png_async(
                    btc_df.tail(80), "BTCUSDT — 4H",
                    cfg.charts.width, cfg.charts.height,
                    btc_chart_path, btc_sr
                )
            else:
                render_pro_chart(btc_df.tail(100), "BTCUSDT — 4H", btc_chart_path, btc_sr)
            
            charts.append(btc_chart_path)
            logging.info(f"График BTC создан: {btc_chart_path}")
    except Exception as e:
        logging.error(f"Не удалось создать график BTC: {e}")
    
    # График ETH (4H)
    if eth_result:
        try:
            eth_ohlcv = await fetch_ohlcv("bybit", "ETHUSDT", "4h", 150)
            if not eth_ohlcv:
                eth_ohlcv = await fetch_ohlcv("mexc", "ETHUSDT", "4h", 150)
            
            if eth_ohlcv and len(eth_ohlcv) >= 50:
                eth_df = ohlcv_to_dataframe(eth_ohlcv)
                eth_df = add_indicators(eth_df)
                
                eth_sr = []
                if "4h" in eth_result.tf_analysis:
                    eth_sr = eth_result.tf_analysis["4h"].key_levels[:5]
                if not eth_sr:
                    eth_sr = find_support_resistance_levels(eth_df, window=10, num_levels=3)
                
                eth_chart_path = os.path.join(out_dir, f"eth_overview_{timestamp}.png")
                
                if getattr(cfg.charts, "renderer", "png_plot") == "tv_lightweight":
                    await render_tv_png_async(
                        eth_df.tail(80), "ETHUSDT — 4H",
                        cfg.charts.width, cfg.charts.height,
                        eth_chart_path, eth_sr
                    )
                else:
                    render_pro_chart(eth_df.tail(100), "ETHUSDT — 4H", eth_chart_path, eth_sr)
                
                charts.append(eth_chart_path)
                logging.info(f"График ETH создан: {eth_chart_path}")
        except Exception as e:
            logging.error(f"Не удалось создать график ETH: {e}")
    
    return charts
