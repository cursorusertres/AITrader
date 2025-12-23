"""
Одноразовый скрипт генерации чернового обзора:
BTC + ETH + 2 альта с графиками и текстом в @testforanal.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime

from aiogram import Bot
from aiogram.types import FSInputFile

from src.config import load_config
from src.data.exchanges import fetch_ohlcv
from src.charts.plot import ohlcv_to_dataframe, render_candles_png
from src.indicators.tech import add_indicators, find_support_resistance_levels
from src.selection.assets import build_watchlist
from src.news.telegram_parser import fetch_crypto_hd_news, filter_relevant_news
from src.posting.narrative_generator import analyze_market_narrative


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = load_config()
    
    bot_token = cfg.bot_token
    if not bot_token:
        from pathlib import Path
        env_path = Path(".env").resolve()
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip().lstrip("\ufeff")
                if line.startswith("TELEGRAM_BOT_TOKEN="):
                    bot_token = line.split("=", 1)[1].strip().strip('"').strip("'")
                    break
    assert bot_token, "TELEGRAM_BOT_TOKEN пуст"
    
    logging.info("Формирование вочлиста…")
    try:
        watchlist = await asyncio.wait_for(build_watchlist(cfg), timeout=10.0)
    except Exception:
        watchlist = cfg.markets.pairs_static
    
    # Ограничим до 4: BTC, ETH + до 2 альтов (убираем стейблы)
    symbols = [s for s in watchlist if "USDC" not in s and "USDT" not in s.replace("USDT", "")][:4]
    logging.info(f"Вочлист для обзора: {symbols}")
    
    bot = Bot(token=bot_token)
    await bot.delete_webhook(drop_pending_updates=True)
    
    # Получаем новости из @crypto_hd
    news = fetch_crypto_hd_news(limit=5)
    
    for symbol in symbols:
        logging.info(f"Обработка {symbol}…")
        
        # Получаем OHLCV
        ohlcv = None
        for ex_id in cfg.markets.exchanges_priority:
            ohlcv = await fetch_ohlcv(ex_id, symbol, timeframe="1h", limit=300)
            if ohlcv:
                break
        
        if not ohlcv:
            logging.warning(f"Не удалось получить данные для {symbol}, пропускаем")
            continue
        
        df = ohlcv_to_dataframe(ohlcv, tz=cfg.app.timezone)
        df = add_indicators(df)
        
        # Находим S/R уровни
        sr_levels = find_support_resistance_levels(df, window=10, num_levels=3)
        logging.info(f"S/R уровни {symbol}: {sr_levels}")
        
        # Рендерим график (без таймзоны в заголовке, с S/R)
        title = f"{symbol} — 1H"
        out_path = os.path.join("out", "charts", f"{symbol.lower()}_draft_{int(datetime.now().timestamp())}.png")
        try:
            png_path = render_candles_png(df, title, cfg.charts.width, cfg.charts.height, out_path, sr_levels)
        except Exception as e:
            logging.error(f"Ошибка рендера {symbol}: {e}")
            continue
        
        # Фильтруем релевантные новости по тикеру
        symbol_base = symbol.replace("USDT", "").replace("USDC", "")
        relevant_news = filter_relevant_news(news, [symbol_base, "crypto", "btc", "market"])
        
        # Генерируем живой нарратив
        caption = analyze_market_narrative(symbol, df, sr_levels, relevant_news)
        
        # Debug: проверим caption
        logging.info(f"Caption length: {len(caption)}")
        logging.debug(f"Caption preview: {caption[:300]}")
        
        # Отправляем
        photo = FSInputFile(png_path)
        try:
            await bot.send_photo(chat_id=cfg.app.drafts_channel, photo=photo, caption=caption, parse_mode="HTML")
        except Exception as e:
            logging.error(f"Ошибка отправки {symbol}: {e}")
            # Попробуем без HTML
            await bot.send_photo(chat_id=cfg.app.drafts_channel, photo=photo, caption=caption[:500])
        logging.info(f"Отправлен пост {symbol}")
        
        await asyncio.sleep(1)
    
    await bot.session.close()
    logging.info("Готово! Проверьте канал @testforanal")


if __name__ == "__main__":
    asyncio.run(main())

