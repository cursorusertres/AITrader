from __future__ import annotations

import asyncio
import os
from datetime import datetime
import logging

from aiogram import Bot
from aiogram.types import FSInputFile

from src.config import load_config
from src.data.exchanges import fetch_ohlcv
from src.charts.plot import ohlcv_to_dataframe, render_candles_png
from src.charts.plot_pro import render_pro_chart
from src.charts.tv_lightweight import render_tv_png_async
from src.indicators.tech import add_indicators, find_support_resistance_levels
from src.selection.assets import build_watchlist
from src.news.telegram_parser import fetch_crypto_hd_news, filter_relevant_news, create_news_summary
from src.posting.modular_generator import generate_modular_post


async def smoke_test() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.info("Loading config…")
    cfg = load_config()
    bot_token = cfg.bot_token
    if not bot_token:
        # Extra fallback: read from local .env beside run.py
        try:
            from pathlib import Path

            env_path = Path(".env").resolve()
            if env_path.exists():
                for line in env_path.read_text(encoding="utf-8").splitlines():
                    line = line.strip().lstrip("\ufeff")
                    if line.startswith("TELEGRAM_BOT_TOKEN="):
                        bot_token = line.split("=", 1)[1].strip().strip('"').strip("'")
                        break
        except Exception:
            pass
    assert bot_token, "TELEGRAM_BOT_TOKEN is empty. Please set it in .env"

    import asyncio as aio
    logging.info("Building watchlist…")
    try:
        watchlist = await aio.wait_for(build_watchlist(cfg), timeout=8.0)
    except Exception:
        watchlist = cfg.markets.pairs_static
    # Убираем стейблы
    watchlist = [s for s in watchlist if "USDC" not in s and "USDT" not in s.replace("USDT", "")]
    symbol = watchlist[0] if watchlist else "BTCUSDT"
    
    logging.info(f"Fetching OHLCV for {symbol} from Bybit…")
    ohlcv = await fetch_ohlcv("bybit", symbol, timeframe="1h", limit=300)
    if ohlcv is None:
        logging.warning("Bybit failed, trying MEXC…")
        ohlcv = await fetch_ohlcv("mexc", symbol, timeframe="1h", limit=300)
        assert ohlcv, "Failed to fetch OHLCV from both Bybit and MEXC"

    df = ohlcv_to_dataframe(ohlcv, tz=cfg.app.timezone)
    df = add_indicators(df)
    
    # Находим S/R уровни
    sr_levels = find_support_resistance_levels(df, window=10, num_levels=3)
    logging.info(f"S/R levels: {sr_levels}")
    
    # Получаем новости
    news = fetch_crypto_hd_news(limit=5)
    symbol_base = symbol.replace("USDT", "").replace("USDC", "")
    relevant_news = filter_relevant_news(news, [symbol_base, "crypto", "btc", "market"])
    
    # Рендерим график (без таймзоны, с S/R)
    # Выбираем таймфреймы в зависимости от контекста
    import random
    
    # Для главных монет (BTC, ETH) - старшие ТФ для общей картины
    if symbol in ["BTCUSDT", "ETHUSDT"]:
        use_two_charts = random.choice([True, False])
        if use_two_charts:
            timeframe_configs = random.choice([
                [("1H", 150), ("4H", 100)],
                [("4H", 100), ("1D", 60)],
                [("1H", 200), ("1D", 60)]
            ])
        else:
            timeframe_configs = random.choice([
                [("1H", 200), None],
                [("4H", 150), None]
            ])
    else:
        # Для альткоинов - младшие ТФ для детального разбора
        use_two_charts = random.choice([True, False])
        if use_two_charts:
            timeframe_configs = random.choice([
                [("15m", 200), ("1H", 150)],
                [("1H", 150), ("4H", 100)]
            ])
        else:
            timeframe_configs = random.choice([
                [("15m", 200), None],
                [("1H", 150), None]
            ])
    
    out_dir = os.path.join("out", "charts")
    charts = []
    
    # Загружаем данные для разных таймфреймов
    for i, config in enumerate(timeframe_configs[:2] if use_two_charts else timeframe_configs[:1]):
        if config is None:
            break
            
        tf, limit = config
        
        # Конвертируем таймфрейм в формат для биржи
        tf_map = {"5m": "5m", "15m": "15m", "1H": "1h", "4H": "4h", "1D": "1d"}
        exchange_tf = tf_map.get(tf, "1h")
        
        # Загружаем данные для конкретного таймфрейма
        logging.info(f"Fetching {tf} data for {symbol}…")
        ohlcv_tf = await fetch_ohlcv("bybit", symbol, exchange_tf, limit)
        
        # Проверяем что данные получены
        if not ohlcv_tf or len(ohlcv_tf) < 10:
            logging.warning(f"Failed to fetch {tf} data, using main dataframe")
            # Используем основной датафрейм как фолбэк
            df_tf = df.copy()
        else:
            df_tf = ohlcv_to_dataframe(ohlcv_tf)
            # Добавляем индикаторы
            df_tf = add_indicators(df_tf)
        
        # Рендерим график
        title = f"{symbol} — {tf}"
        out_path = os.path.join(out_dir, f"test_{int(datetime.now().timestamp())}_{tf}.png")
        logging.info(f"Rendering {tf} chart…")
        
        # Используем те же S/R уровни (они универсальны)
        if getattr(cfg.charts, "renderer", "png_plot") == "tv_lightweight":
            await render_tv_png_async(df_tf.tail(100), title, cfg.charts.width, cfg.charts.height, out_path, sr_levels)
        else:
            render_pro_chart(df_tf.tail(100), title, out_path, sr_levels)
        charts.append(FSInputFile(out_path))
    
    # Генерируем живой текст
    news_data = None
    if relevant_news:
        # Создаём краткую выжимку новости со ссылкой
        title, link = relevant_news[0]
        news_data = create_news_summary(title, link)
    
    # Передаём информацию о таймфрейме для соответствующего стиля текста
    primary_tf = timeframe_configs[0][0] if timeframe_configs and timeframe_configs[0] else "1H"
    is_major_coin = symbol in ["BTCUSDT", "ETHUSDT"]
    
    caption = generate_modular_post(df, sr_levels, news_data, primary_tf, is_major_coin)

    bot = Bot(token=bot_token)
    logging.info("Connecting to Telegram…")
    await bot.delete_webhook(drop_pending_updates=True)
    logging.info("Sending post…")
    
    if len(charts) == 1:
        # Один график - отправляем как обычное фото
        await bot.send_photo(chat_id=cfg.app.drafts_channel, photo=charts[0], caption=caption, parse_mode="HTML")
    else:
        # Несколько графиков - media group
        media = []
        for i, chart in enumerate(charts):
            media_item = {"type": "photo", "media": chart}
            if i == len(charts) - 1:  # Подпись к последнему фото
                media_item["caption"] = caption
                media_item["parse_mode"] = "HTML"
            media.append(media_item)
        await bot.send_media_group(chat_id=cfg.app.drafts_channel, media=media)
    await bot.session.close()


if __name__ == "__main__":
    asyncio.run(smoke_test())


