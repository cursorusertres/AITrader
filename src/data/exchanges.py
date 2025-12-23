from __future__ import annotations

import asyncio
from typing import List, Optional

import ccxt.async_support as ccxt  # type: ignore


EXCHANGE_ID_MAP = {
    "bybit": ccxt.bybit,
    "mexc": ccxt.mexc,
}


async def _create_exchange(exchange_id: str):
    klass = EXCHANGE_ID_MAP.get(exchange_id.lower())
    if not klass:
        return None
    return klass({
        "enableRateLimit": True,
        "timeout": 20000,  # Увеличен timeout до 20 секунд
        "options": {"defaultType": "spot"},
    })


async def fetch_ohlcv(exchange_id: str, symbol: str, timeframe: str = "1h", limit: int = 300):
    ex = await _create_exchange(exchange_id)
    if ex is None:
        return None
    try:
        # Обработка timeout при загрузке рынков
        try:
            await asyncio.wait_for(ex.load_markets(), timeout=15.0)
        except (asyncio.TimeoutError, Exception) as e:
            # Если не удалось загрузить рынки, пробуем работать напрямую
            import logging
            logging.warning(f"Failed to load markets for {exchange_id}: {e}. Trying direct fetch...")
        
        if symbol not in ex.symbols:
            # try symbol with slash
            if symbol.endswith("USDT"):
                s = symbol[:-4] + "/USDT"
                if s in ex.symbols:
                    symbol = s
        data = await ex.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)
        return data
    except (asyncio.TimeoutError, Exception) as e:
        import logging
        logging.warning(f"fetch_ohlcv failed for {exchange_id} {symbol}: {e}")
        return None
    finally:
        if ex:
            await ex.close()


async def fetch_ticker_24h(exchange_id: str, symbol: str):
    ex = await _create_exchange(exchange_id)
    if ex is None:
        return None
    try:
        # Обработка timeout при загрузке рынков
        try:
            await asyncio.wait_for(ex.load_markets(), timeout=15.0)
        except (asyncio.TimeoutError, Exception) as e:
            import logging
            logging.warning(f"Failed to load markets for {exchange_id}: {e}. Trying direct fetch...")
        
        if symbol not in ex.symbols and symbol.endswith("USDT"):
            s = symbol[:-4] + "/USDT"
            if s in ex.symbols:
                symbol = s
        ticker = await ex.fetch_ticker(symbol)
        return ticker
    except (asyncio.TimeoutError, Exception) as e:
        import logging
        logging.warning(f"fetch_ticker_24h failed for {exchange_id} {symbol}: {e}")
        return None
    finally:
        if ex:
            await ex.close()


async def select_top_altcoins(exchange_order: List[str], max_count: int, min_volume_usdt_24h: float, min_price_usdt: float) -> List[str]:
    """Fast selection using fetch_tickers (single request) when available.
    Falls back to per-symbol only if necessary, but returns early.
    """
    candidates: List[str] = []

    for ex_id in exchange_order:
        ex = await _create_exchange(ex_id)
        if ex is None:
            continue
        try:
            # Обработка timeout при загрузке рынков
            try:
                await asyncio.wait_for(ex.load_markets(), timeout=15.0)
            except (asyncio.TimeoutError, Exception) as e:
                import logging
                logging.warning(f"Failed to load markets for {ex_id}: {e}. Trying direct fetch...")
            
            tickers = None
            try:
                # Prefer single bulk call
                tickers = await ex.fetch_tickers()
            except Exception:
                tickers = None

            if tickers:
                for symbol, ticker in tickers.items():
                    if not symbol.endswith("/USDT"):
                        continue
                    base = symbol.split("/")[0]
                    if base in ("BTC", "ETH", "USDT"):
                        continue
                    if base.endswith("UP") or base.endswith("DOWN") or base.endswith("3L") or base.endswith("3S"):
                        continue
                    last = float((ticker or {}).get("last") or 0.0)
                    quote_vol = float((ticker or {}).get("quoteVolume") or 0.0)
                    if last >= min_price_usdt and quote_vol >= min_volume_usdt_24h:
                        candidates.append((symbol.replace("/USDT", "USDT"), quote_vol))
            else:
                # Minimal fallback: check a small subset only
                subset = [s for s in ex.symbols if s.endswith("/USDT")][:50]
                for symbol in subset:
                    base = symbol.split("/")[0]
                    if base in ("BTC", "ETH", "USDT"):
                        continue
                    if base.endswith("UP") or base.endswith("DOWN") or base.endswith("3L") or base.endswith("3S"):
                        continue
                    try:
                        ticker = await ex.fetch_ticker(symbol)
                        if not ticker:
                            continue
                        last = float(ticker.get("last") or 0.0)
                        quote_vol = float(ticker.get("quoteVolume") or 0.0)
                        if last >= min_price_usdt and quote_vol >= min_volume_usdt_24h:
                            candidates.append((symbol.replace("/USDT", "USDT"), quote_vol))
                    except Exception:
                        continue
        finally:
            await ex.close()

        if candidates:
            break

    candidates.sort(key=lambda x: x[1], reverse=True)
    return [c[0] for c in candidates[:max_count]]


