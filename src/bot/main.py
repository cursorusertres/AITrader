from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from pathlib import Path
from datetime import datetime

from aiogram import Bot, Dispatcher, Router, F
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, FSInputFile
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from src.config import load_config
from src.posting.market_overview import generate_market_overview
from src.posting.coin_analysis import generate_coin_analysis, find_trending_coin
from src.posting.news_digest import generate_news_digest
from src.posting.html_validator import HTMLValidator
from src.trading.data_clients import BybitDataClient, CoinalyzeClient
from src.trading.signals import SignalEngine, SignalAutoRunner
from src.trading.watchers import TelegramNewsWatcher
from src.trading.journal import TradeJournal, TradeTracker, TrackerConfig, export_trades_xlsx


# ──────────────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────────────
_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(text: str) -> str:
    """
    Упрощённый fallback: снимаем HTML-теги и минимально нормализуем пробелы.
    Нужен только для аварийной отправки, если Telegram отверг parse_mode=HTML.
    """
    t = _TAG_RE.sub("", text or "")
    # Telegram иногда "ругается" на невидимые символы — подчистим самое частое.
    t = t.replace("\u200b", "").replace("\ufeff", "")
    return t.strip()


def _format_signal_context(signal) -> str:
    """
    Компактный блок контекста/рисков для ручной торговли.
    Не влияет на логику сигнала — только формат выдачи.
    """
    try:
        raw = signal.raw or {}
    except Exception:
        raw = {}

    lines: list[str] = []

    # MTF consensus snapshot
    mtf = raw.get("mtf_analysis")
    try:
        trends = getattr(mtf, "trends", None)
        if isinstance(trends, dict) and trends:
            dir_target = "bullish" if "Long" in signal.direction else "bearish"
            conf = sum(1 for t in trends.values() if t == dir_target)
            total = len(trends)
            lines.append(f"🧩 MTF: {conf}/{total} TF за {dir_target} ({', '.join([f'{k}:{v[:1]}' for k,v in trends.items()])})")
    except Exception:
        pass

    # Session
    si = raw.get("session_info")
    try:
        cur = getattr(si, "current_session", None)
        vol = getattr(si, "volatility_expected", None)
        rec = getattr(si, "recommended_action", None)
        if cur or vol or rec:
            parts = [p for p in [cur, vol, rec] if p]
            lines.append("⏰ Session: " + " / ".join(map(str, parts)))
    except Exception:
        pass

    # Liquidations bias
    la = raw.get("liq_analysis")
    try:
        bias = getattr(la, "bias", None)
        if bias and bias != "neutral":
            lines.append(f"💧 Liq bias: {bias}")
    except Exception:
        pass

    # Order flow summary
    of = raw.get("order_flow")
    try:
        sig = getattr(of, "signal", None)
        imb = getattr(of, "imbalance_score", None)
        ll = getattr(of, "is_low_liquidity", None)
        parts = []
        if sig:
            parts.append(str(sig))
        if imb is not None:
            try:
                parts.append(f"{float(imb):+.0f}")
            except Exception:
                parts.append(str(imb))
        if ll:
            parts.append("low_liq")
        if parts:
            lines.append("📊 OrderFlow: " + " | ".join(parts))
    except Exception:
        pass

    if not lines:
        return ""
    return "\n\n" + "🧠 <b>Контекст:</b>\n" + "\n".join([f"• {l}" for l in lines])


def _signed_move_pct(direction: str, entry: float, exit_price: float) -> float:
    if entry <= 0:
        return 0.0
    move = ((exit_price - entry) / entry) * 100.0
    return -move if "Short" in direction else move


_SA_CACHE: dict = {"ts": 0.0, "days": 30, "trades": []}


def _self_analysis_block(signal, journal: TradeJournal, *, days: int = 30, min_n: int = 30) -> str:
    """
    Self-analysis по истории за N дней. Безопасно:
    - никаких сетевых запросов
    - показываем только если статистики достаточно (N >= min_n)
    - это advisory, НЕ влияет на выбор сигнала
    """
    from datetime import timezone, timedelta

    # Кэшируем чтение журнала на короткое время, чтобы не парсить JSON на каждый запрос.
    now_ts = time.time()
    cache_ok = (
        isinstance(_SA_CACHE.get("trades"), list)
        and (now_ts - float(_SA_CACHE.get("ts", 0.0)) < 30.0)
        and int(_SA_CACHE.get("days", 30)) == int(days)
    )
    if cache_ok:
        trades = _SA_CACHE["trades"]
    else:
        trades = journal.list_trades()
        _SA_CACHE["trades"] = trades
        _SA_CACHE["ts"] = now_ts
        _SA_CACHE["days"] = int(days)

    if not trades:
        return ""

    dt_from = datetime.now(timezone.utc) - timedelta(days=int(days))

    def _parse_iso_safe(s: str | None) -> datetime | None:
        if not s:
            return None
        try:
            return datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None

    # Recent subset
    recent = []
    for t in trades:
        opened = _parse_iso_safe(getattr(t, "opened_at", None))
        if opened and opened >= dt_from:
            recent.append(t)
    if not recent:
        return ""

    # Helpers to compute "signature" buckets
    def _confidence_bin(v: float | None) -> str:
        if v is None:
            return "c:unknown"
        try:
            x = float(v)
        except Exception:
            return "c:unknown"
        if x < 20:
            return "c:0-20"
        if x < 40:
            return "c:20-40"
        if x < 60:
            return "c:40-60"
        if x < 80:
            return "c:60-80"
        return "c:80-100"

    def _mtf_bucket_from_raw(raw: dict) -> str:
        mtf = raw.get("mtf_analysis")
        try:
            trends = getattr(mtf, "trends", None)
            if not isinstance(trends, dict) or not trends:
                return "mtf:unknown"
            dir_target = "bullish" if "Long" in signal.direction else "bearish"
            conf = sum(1 for x in trends.values() if x == dir_target)
            total = len(trends)
            # bucket by ratio
            ratio = conf / total if total else 0.0
            if ratio >= 0.75:
                return "mtf:strong"
            if ratio >= 0.5:
                return "mtf:mid"
            return "mtf:weak"
        except Exception:
            return "mtf:unknown"

    def _liq_bucket_from_raw(raw: dict) -> str:
        la = raw.get("liq_analysis")
        try:
            bias = getattr(la, "bias", None)
        except Exception:
            bias = None
        if not bias or bias == "neutral":
            return "liq:neutral"
        # how bias aligns with direction
        if bias == "hunt_shorts":
            return "liq:with" if "Long" in signal.direction else "liq:against"
        if bias == "hunt_longs":
            return "liq:with" if "Short" in signal.direction else "liq:against"
        return "liq:other"

    def _session_bucket_from_raw(raw: dict) -> str:
        si = raw.get("session_info")
        try:
            rec = getattr(si, "recommended_action", None)
        except Exception:
            rec = None
        return f"session:{rec}" if rec else "session:unknown"

    def _low_liq_bucket_from_raw(raw: dict) -> str:
        of = raw.get("order_flow")
        try:
            ll = getattr(of, "is_low_liquidity", None)
        except Exception:
            ll = None
        if ll is True:
            return "of:lowliq"
        if ll is False:
            return "of:ok"
        return "of:unknown"

    def _extract_raw_from_trade_context(t) -> dict:
        # TradeRecord stores selected fields in context, not raw; use what we have.
        ctx = getattr(t, "context", {}) or {}
        raw: dict = {}

        # confidence
        raw["confidence"] = ctx.get("confidence")

        # mtf trends snapshot
        mtf = ctx.get("mtf") or {}
        if isinstance(mtf, dict):
            # Represent as pseudo-object with trends dict so helper can reuse logic.
            class _MTF:
                pass
            o = _MTF()
            setattr(o, "trends", mtf.get("trends") if isinstance(mtf.get("trends"), dict) else None)
            raw["mtf_analysis"] = o

        # session snapshot
        ses = ctx.get("session") or {}
        if isinstance(ses, dict):
            class _SI:
                pass
            o = _SI()
            setattr(o, "recommended_action", ses.get("recommended_action"))
            raw["session_info"] = o

        # liq bias snapshot
        liq = ctx.get("liq_analysis") or {}
        if isinstance(liq, dict):
            class _LA:
                pass
            o = _LA()
            setattr(o, "bias", liq.get("bias"))
            raw["liq_analysis"] = o

        # order flow snapshot
        of = ctx.get("order_flow") or {}
        if isinstance(of, dict):
            class _OF:
                pass
            o = _OF()
            setattr(o, "is_low_liquidity", of.get("is_low_liquidity"))
            raw["order_flow"] = o

        return raw

    # Current signal signature (raw)
    try:
        sig_raw_now = signal.raw or {}
    except Exception:
        sig_raw_now = {}

    sig_now = {
        "dir": "dir:long" if "Long" in signal.direction else "dir:short",
        "conf": _confidence_bin(getattr(signal, "confidence", None)),
        "mtf": _mtf_bucket_from_raw(sig_raw_now),
        "session": _session_bucket_from_raw(sig_raw_now),
        "of": _low_liq_bucket_from_raw(sig_raw_now),
        "liq": _liq_bucket_from_raw(sig_raw_now),
    }

    # Virtual-closed threshold for analytics (same logic as /stats)
    PNL_AUTO_CLOSED_THRESHOLD = 100.0

    def _is_effectively_closed(t) -> bool:
        st = getattr(t, "status", "")
        if st and st != "open":
            return True
        pnl = getattr(t, "pnl_leveraged_pct", None)
        try:
            return pnl is not None and float(pnl) > PNL_AUTO_CLOSED_THRESHOLD
        except Exception:
            return False

    # Build pool of effectively-closed trades with features
    pool = []
    for t in recent:
        if not _is_effectively_closed(t):
            continue
        # Only count trades with pnl as outcomes
        pnl = getattr(t, "pnl_leveraged_pct", None)
        if pnl is None:
            continue
        try:
            pnl_f = float(pnl)
        except Exception:
            continue
        raw_t = _extract_raw_from_trade_context(t)
        feat = {
            "dir": "dir:long" if "Long" in getattr(t, "direction", "") else "dir:short",
            "conf": _confidence_bin(raw_t.get("confidence")),
            "mtf": _mtf_bucket_from_raw(raw_t),
            "session": _session_bucket_from_raw(raw_t),
            "of": _low_liq_bucket_from_raw(raw_t),
            "liq": _liq_bucket_from_raw(raw_t),
        }
        pool.append((t, pnl_f, feat))

    if not pool:
        return ""

    # Progressive relaxation of matching keys to reach enough N
    key_orders = [
        ["dir", "conf", "mtf", "session", "of", "liq"],  # strict
        ["dir", "conf", "mtf", "session", "liq"],
        ["dir", "conf", "mtf", "session"],
        ["dir", "conf", "mtf"],
        ["dir", "conf"],
        ["dir"],
    ]

    best_match = []
    best_keys = []
    for keys in key_orders:
        matched = []
        for t, pnl_f, feat in pool:
            ok = True
            for k in keys:
                if feat.get(k) != sig_now.get(k):
                    ok = False
                    break
            if ok:
                matched.append((t, pnl_f))
        if len(matched) > len(best_match):
            best_match = matched
            best_keys = keys
        if len(matched) >= min_n:
            best_match = matched
            best_keys = keys
            break

    n = len(best_match)
    if n < min_n:
        return ""

    pnls = [p for _, p in best_match]
    wins = sum(1 for p in pnls if p > 0)
    winrate = (wins / n) * 100.0 if n else 0.0
    avg_pnl = (sum(pnls) / n) if n else 0.0

    # MAE/MFE (if present)
    maes = [float(getattr(t, "mae_pct", 0.0) or 0.0) for t, _ in best_match]
    mfes = [float(getattr(t, "mfe_pct", 0.0) or 0.0) for t, _ in best_match]
    avg_mae = (sum(maes) / len(maes)) if maes else 0.0
    avg_mfe = (sum(mfes) / len(mfes)) if mfes else 0.0

    # Explain matching compactly
    match_label = " / ".join(best_keys)
    return (
        "\n\n"
        "🧾 <b>Self‑analysis (30д)</b>\n"
        f"• выборка: <b>{n}</b> (match: {match_label})\n"
        f"• win rate: <b>{winrate:.1f}%</b> | avg pnl(lev): <b>{avg_pnl:+.1f}%</b>\n"
        f"• avg MAE: <b>{avg_mae:.2f}%</b> | avg MFE: <b>{avg_mfe:.2f}%</b>"
    )

# Состояния для ввода пары
class CoinAnalysisStates(StatesGroup):
    waiting_for_symbol = State()


# Создаём роутер
router = Router()


async def send_charts_with_caption(
    message_or_callback: Message | CallbackQuery,
    charts: list[str],
    caption: str
) -> None:
    """
    Отправляет графики с подписью.
    Если текст > 1024 символов — графики отдельно, текст отдельно.
    
    Telegram лимиты:
    - caption для фото/медиа: 1024 символов
    - обычное сообщение: 4096 символов
    """
    from aiogram.types import InputMediaPhoto
    
    # Валидация HTML перед отправкой
    caption = HTMLValidator.validate_and_fix(caption)
    
    # Определяем chat_id и bot
    if isinstance(message_or_callback, Message):
        chat_id = message_or_callback.chat.id
        bot = message_or_callback.bot
    else:
        chat_id = message_or_callback.message.chat.id
        bot = message_or_callback.message.bot
    
    CAPTION_LIMIT = 1024
    
    if len(caption) > CAPTION_LIMIT and charts:
        # Длинный текст — отправляем графики и текст отдельно
        
        # 1. Графики без подписи
        if len(charts) == 1:
            photo = FSInputFile(charts[0])
            await bot.send_photo(chat_id=chat_id, photo=photo)
        else:
            media = [InputMediaPhoto(media=FSInputFile(path)) for path in charts]
            await bot.send_media_group(chat_id=chat_id, media=media)
        
        # 2. Длинный текст отдельным сообщением
        await bot.send_message(
            chat_id=chat_id,
            text=caption,
            parse_mode="HTML",
            disable_web_page_preview=True
        )
    
    elif charts:
        # Короткий текст — можно в caption
        if len(charts) == 1:
            photo = FSInputFile(charts[0])
            await bot.send_photo(
                chat_id=chat_id,
                photo=photo,
                caption=caption,
                parse_mode="HTML"
            )
        else:
            media = []
            for i, chart_path in enumerate(charts):
                photo = FSInputFile(chart_path)
                if i == len(charts) - 1:
                    media.append(InputMediaPhoto(media=photo, caption=caption, parse_mode="HTML"))
                else:
                    media.append(InputMediaPhoto(media=photo))
            
            await bot.send_media_group(chat_id=chat_id, media=media)
    
    else:
        # Нет графиков — просто текст
        await bot.send_message(
            chat_id=chat_id,
            text=caption,
            parse_mode="HTML"
        )


_signal_engine: SignalEngine | None = None
_bybit_client: BybitDataClient | None = None
_coinalyze_client: CoinalyzeClient | None = None
# Trade journal/tracker (paper trades)
_trade_journal: TradeJournal | None = None
_trade_tracker: TradeTracker | None = None
# Deprecated: WS ликвидаций теперь управляется внутри SignalEngine (лениво по feature-flag).
_liq_ws = None


def _setup_signals_file_logging() -> None:
    """
    Отдельный лог-файл для сигналов.
    Важно: в коде сигналов часто используется root logger, поэтому фильтруем по тексту сообщения.
    """
    root_logger = logging.getLogger()
    logs_dir = Path("logs")
    logs_dir.mkdir(exist_ok=True)
    log_path = logs_dir / "signals.log"

    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    handler.setFormatter(fmt)

    keywords = (
        "SignalEngine",
        "Coinalyze",
        "OrderFlow",
        "NewsWatcher",
        "TelegramNewsWatcher",
        "LiquidationsWS",
        "LLMClient",
        "FORCED SIGNAL",
        "Auto-signal",
        "SIGNAL_RUN_METRICS",
    )

    class _SignalsFilter(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:  # type: ignore[override]
            try:
                msg = record.getMessage()
            except Exception:
                return False
            return any(k in msg for k in keywords)

    handler.addFilter(_SignalsFilter())
    # Не добавляем второй раз (если hot-reload / повторный запуск внутри процесса)
    for h in root_logger.handlers:
        if isinstance(h, logging.FileHandler) and getattr(h, "baseFilename", "") == str(log_path):
            return
    root_logger.addHandler(handler)


def get_main_keyboard() -> InlineKeyboardMarkup:
    """Главная клавиатура с кнопками форматов постов."""
    buttons = [
        [InlineKeyboardButton(text="📊 Общая картина рынка", callback_data="market_overview")],
        [InlineKeyboardButton(text="🔍 Анализ конкретной монеты", callback_data="coin_manual")],
        [InlineKeyboardButton(text="🚀 Растущая монета (авто)", callback_data="coin_trending")],
        [InlineKeyboardButton(text="📰 Новостной дайджест", callback_data="news_digest")],
        [InlineKeyboardButton(text="⚡ Торговый сигнал", callback_data="signal_manual")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


async def get_signal_engine(cfg=None, allow_disabled=False) -> SignalEngine:
    """
    Получить или создать SignalEngine.
    
    Args:
        cfg: Конфиг (если None, загружается автоматически)
        allow_disabled: Если True, позволяет создать engine даже если signals.enabled=False
    """
    global _signal_engine, _bybit_client, _coinalyze_client
    if _signal_engine is None:
        if cfg is None:
            cfg = load_config()
        if not cfg.signals.enabled and not allow_disabled:
            raise RuntimeError("Signal engine disabled in config")
        if _bybit_client is None:
            _bybit_client = BybitDataClient(
                api_key=os.getenv("BYBIT_API_KEY"),
                api_secret=os.getenv("BYBIT_API_SECRET"),
            )
        if _coinalyze_client is None:
            env_name = cfg.signals.data.coinalyze_api_key_env or "COINALYZE_API_KEY"
            key = os.getenv(env_name, "").strip()
            if key:
                _coinalyze_client = CoinalyzeClient(api_key=key)
        _signal_engine = SignalEngine(
            config=cfg.signals,
            bybit_client=_bybit_client,
            coinalyze_client=_coinalyze_client,
        )
    return _signal_engine


@router.message(Command("start"))
async def cmd_start(message: Message):
    """Обработчик команды /start."""
    await message.answer(
        "👋 <b>Бот аналитики крипто-рынка</b>\n\n"
        "Выберите формат поста:\n\n"
        "📊 <b>Общая картина</b> — обзор за вчера+ночь, BTC/ETH/альты, ожидания\n"
        "🔍 <b>Анализ монеты</b> — введите пару (например, XMRUSDT)\n"
        "🚀 <b>Растущая монета</b> — автоматический выбор по росту за 6-12ч\n"
        "📰 <b>Новости</b> — дайджест свежих новостей по крипте\n",
        parse_mode="HTML",
        reply_markup=get_main_keyboard()
    )


@router.message(Command("menu"))
async def cmd_menu(message: Message):
    """Показать главное меню."""
    await message.answer(
        "📋 <b>Главное меню</b>\n\nВыберите формат:",
        parse_mode="HTML",
        reply_markup=get_main_keyboard()
    )


# ========== ОБРАБОТЧИКИ КНОПОК ==========

@router.callback_query(F.data == "market_overview")
async def callback_market_overview(callback: CallbackQuery):
    """Генерация общей картины рынка."""
    await callback.answer()
    await callback.message.edit_text(
        "⏳ Собираю данные по рынку...\n"
        "Это займёт 15-30 секунд.",
        parse_mode="HTML"
    )
    
    try:
        cfg = load_config()
        
        # Генерируем обзор рынка
        result = await generate_market_overview(cfg)
        
        if result["error"]:
            await callback.message.edit_text(
                f"❌ Ошибка при генерации обзора:\n{result['error']}",
                reply_markup=get_main_keyboard()
            )
            return
        
        # Отправляем пост
        charts = result.get("charts", [])
        caption = result["text"]
        
        await send_charts_with_caption(callback, charts, caption)
        
        # Возвращаем меню
        await callback.message.answer("✅ Готово!", reply_markup=get_main_keyboard())
        
    except Exception as e:
        logging.error(f"Ошибка в market_overview: {e}", exc_info=True)
        await callback.message.edit_text(
            f"❌ Произошла ошибка: {str(e)}",
            reply_markup=get_main_keyboard()
        )


@router.callback_query(F.data == "coin_manual")
async def callback_coin_manual(callback: CallbackQuery, state: FSMContext):
    """Запрос анализа по конкретной монете (ввод вручную)."""
    await callback.answer()
    await callback.message.edit_text(
        "🔍 <b>Анализ конкретной монеты</b>\n\n"
        "Введите пару в формате: <code>XMRUSDT</code>, <code>SOLUSDT</code> и т.д.\n\n"
        "Или отправьте /cancel для отмены.",
        parse_mode="HTML"
    )
    await state.set_state(CoinAnalysisStates.waiting_for_symbol)


@router.message(CoinAnalysisStates.waiting_for_symbol)
async def process_symbol_input(message: Message, state: FSMContext):
    """Обработка введённого символа."""
    symbol = message.text.strip().upper()
    
    # Проверка формата
    if not symbol.endswith("USDT") and not symbol.endswith("USDC"):
        await message.answer(
            "⚠️ Неверный формат. Пара должна заканчиваться на USDT или USDC.\n"
            "Пример: <code>BTCUSDT</code>, <code>ETHUSDT</code>",
            parse_mode="HTML"
        )
        return
    
    await state.clear()
    await message.answer(f"⏳ Анализирую {symbol}...\nЭто займёт 10-20 секунд.")
    
    try:
        cfg = load_config()
        
        # Генерируем анализ
        result = await generate_coin_analysis(cfg, symbol)
        
        if result["error"]:
            await message.answer(
                f"❌ Ошибка:\n{result['error']}",
                reply_markup=get_main_keyboard()
            )
            return
        
        # Отправляем результат
        charts = result.get("charts", [])
        caption = result["text"]
        
        await send_charts_with_caption(message, charts, caption)
        
        await message.answer("✅ Готово!", reply_markup=get_main_keyboard())
        
    except Exception as e:
        logging.error(f"Ошибка в coin_manual: {e}", exc_info=True)
        await message.answer(f"❌ Ошибка: {str(e)}", reply_markup=get_main_keyboard())


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    """Отмена текущего действия."""
    await state.clear()
    await message.answer("❌ Отменено.", reply_markup=get_main_keyboard())


async def _generate_signal_for_chat(message: Message) -> None:
    """
    Внутренняя функция генерации сигнала.
    Используется командой /signal и текстовым триггером.
    """
    global _trade_journal
    # Отправляем статус в тот же чат
    progress = await message.answer("⚡ Запуск анализа рынка...")
    
    try:
        # allow_disabled=True позволяет использовать команду даже если автопоиск отключен
        engine = await get_signal_engine(allow_disabled=True)
    except Exception as exc:
        logging.error("Signal engine init failed: %s", exc, exc_info=True)
        await progress.edit_text("❌ Ошибка инициализации сигнального движка. Проверь конфиг.")
        return

    # ⚡ Подтягиваем свежие новости для фундаментала!
    await progress.edit_text("📰 Загружаю новости для фундаментального анализа...")
    news_pulses = None
    try:
        from src.trading.watchers.news_watcher import NewsWatcher
        cfg = load_config()
        news_watcher = NewsWatcher(cfg, check_interval_sec=60)
        news_pulses = await news_watcher.get_recent_pulses()
        if news_pulses:
            logging.info(f"📰 Загружено {len(news_pulses)} новостных импульсов для сигнала")
    except Exception as e:
        logging.warning(f"Не удалось загрузить новости: {e}")
    
    await progress.edit_text("⚡ Сканирую топ фьючерсов Bybit...")
    # Ручной запрос: разрешаем низкую уверенность, но не создаём forced-сигнал при отсутствии кандидатов.
    signal = await engine.scan_market(news_pulses=news_pulses, allow_forced=False, allow_low_confidence=True)

    if not signal:
        await progress.edit_text(
            "⚠️ Сейчас нет сетапа с нужной отдачей. Попробуй позже."
        )
        return

    text = (
        f"⚡ <b>Торговый сигнал</b>\n\n"
        f"{signal.format_plain()}"
        f"{_format_signal_context(signal)}\n\n"
        f"Уверенность: {signal.confidence:.0f}%"
    )
    # Self-analysis: advisory блок по истории (30д). Показываем только если выборка достаточная.
    try:
        if _trade_journal is None:
            _trade_journal = TradeJournal()
        sa = _self_analysis_block(signal, _trade_journal, days=30, min_n=30)
        if sa:
            text += sa
    except Exception:
        pass
    # Валидация HTML перед отправкой (reasoning может содержать новостной текст).
    try:
        text = HTMLValidator.validate_and_fix(text)
    except Exception:
        pass
    try:
        await progress.edit_text(text, parse_mode="HTML")
    except Exception:
        # Fallback: отправляем без HTML, чтобы пользователь получил сигнал.
        await progress.edit_text(_strip_html(text))

    # Save to journal as paper-trade
    try:
        if _trade_journal is None:
            _trade_journal = TradeJournal()
        _trade_journal.create_from_signal(signal, source="manual_cmd", chat_id=message.chat.id)
    except Exception as e:
        logging.debug("TradeJournal: failed to store trade: %s", e)


@router.message(Command("signal"))
async def cmd_signal(message: Message):
    """
    Команда /signal для получения торгового сигнала.
    Работает в группах и личных сообщениях.
    """
    await _generate_signal_for_chat(message)


@router.message(F.text.lower().in_({"сигнал", "signal", "сделка", "trade"}))
async def text_signal_trigger(message: Message, state: FSMContext):
    """
    Текстовый триггер для получения сигнала.
    Срабатывает на слова: сигнал, signal, сделка, trade
    """
    # Не срабатываем если пользователь в состоянии ввода символа
    current_state = await state.get_state()
    if current_state is not None:
        return
    
    await _generate_signal_for_chat(message)


@router.callback_query(F.data == "coin_trending")
async def callback_coin_trending(callback: CallbackQuery):
    """Анализ растущей монеты (автоматический выбор)."""
    await callback.answer()
    await callback.message.edit_text(
        "⏳ Ищу растущую монету...\n"
        "Анализирую топ-альты за последние 6-12 часов."
    )
    
    try:
        cfg = load_config()
        
        # Находим растущую монету
        trending_result = await find_trending_coin(cfg)
        
        if trending_result["error"]:
            await callback.message.edit_text(
                f"❌ {trending_result['error']}",
                reply_markup=get_main_keyboard()
            )
            return
        
        symbol = trending_result["symbol"]
        growth_pct = trending_result["growth_pct"]
        
        await callback.message.edit_text(
            f"🚀 Нашёл: <b>{symbol}</b> (+{growth_pct:.1f}% за 6ч)\n\n"
            f"Генерирую анализ...",
            parse_mode="HTML"
        )
        
        # Генерируем анализ
        result = await generate_coin_analysis(cfg, symbol)
        
        if result["error"]:
            await callback.message.edit_text(
                f"❌ Ошибка:\n{result['error']}",
                reply_markup=get_main_keyboard()
            )
            return
        
        # Отправляем результат
        charts = result.get("charts", [])
        caption = result["text"]
        
        # Заголовок уже есть в тексте (через symbol), просто добавим инфо о росте естественно
        # Находим первый перенос строки после заголовка и вставляем инфо там
        lines = caption.split('\n', 2)
        if len(lines) >= 2:
            caption = f"{lines[0]}\n<i>(+{growth_pct:.1f}% за 6ч)</i>\n{lines[1] if len(lines) > 1 else ''}" + (f"\n{lines[2]}" if len(lines) > 2 else "")
        # НЕ обрезаем - уже обработано в pipeline!
        
        await send_charts_with_caption(callback, charts, caption)
        
        await callback.message.answer("✅ Готово!", reply_markup=get_main_keyboard())
        
    except Exception as e:
        logging.error(f"Ошибка в coin_trending: {e}", exc_info=True)
        await callback.message.edit_text(
            f"❌ Ошибка: {str(e)}",
            reply_markup=get_main_keyboard()
        )


@router.callback_query(F.data == "news_digest")
async def callback_news_digest(callback: CallbackQuery):
    """Генерация новостного дайджеста."""
    await callback.answer()
    await callback.message.edit_text("⏳ Собираю свежие новости...")
    
    try:
        cfg = load_config()
        
        # Генерируем дайджест
        result = await generate_news_digest(cfg)
        
        if result["error"]:
            await callback.message.edit_text(
                f"❌ {result['error']}",
                reply_markup=get_main_keyboard()
            )
            return
        
        text = result["text"]
        # Валидация HTML перед отправкой
        text = HTMLValidator.validate_and_fix(text)
        await callback.message.edit_text(text, parse_mode="HTML")
        await callback.message.answer("✅ Готово!", reply_markup=get_main_keyboard())
        
    except Exception as e:
        logging.error(f"Ошибка в news_digest: {e}", exc_info=True)
        await callback.message.edit_text(
            f"❌ Ошибка: {str(e)}",
            reply_markup=get_main_keyboard()
        )


@router.callback_query(F.data == "signal_manual")
async def callback_signal_manual(callback: CallbackQuery):
    """Генерация торгового сигнала по запросу."""
    global _trade_journal
    await callback.answer()
    message = callback.message
    progress = await message.edit_text("⚡ Запуск анализа рынка...")
    try:
        # allow_disabled=True позволяет использовать кнопку даже если автопоиск отключен
        engine = await get_signal_engine(allow_disabled=True)
    except Exception as exc:
        logging.error("Signal engine init failed: %s", exc, exc_info=True)
        await progress.edit_text("❌ Ошибка инициализации сигнального движка. Проверь конфиг.")
        await message.answer("Вернуться в меню", reply_markup=get_main_keyboard())
        return

    # ⚡ Подтягиваем свежие новости для фундаментала!
    await progress.edit_text("📰 Загружаю новости для фундаментального анализа...")
    news_pulses = None
    try:
        from src.trading.watchers.news_watcher import NewsWatcher
        cfg = load_config()
        news_watcher = NewsWatcher(cfg, check_interval_sec=60)
        news_pulses = await news_watcher.get_recent_pulses()
        if news_pulses:
            logging.info(f"📰 Загружено {len(news_pulses)} новостных импульсов для сигнала")
    except Exception as e:
        logging.warning(f"Не удалось загрузить новости: {e}")
    
    await progress.edit_text("⚡ Сканирую топ фьючерсов Bybit...")
    signal = await engine.scan_market(news_pulses=news_pulses, allow_forced=False, allow_low_confidence=True)

    if not signal:
        await progress.edit_text(
            "⚠️ Сейчас нет сетапа с нужной отдачей. Попробуй позже.",
            reply_markup=get_main_keyboard()
        )
        return

    text = (
        f"⚡ <b>Торговый сигнал</b>\n\n"
        f"{signal.format_plain()}"
        f"{_format_signal_context(signal)}\n\n"
        f"Уверенность: {signal.confidence:.0f}%"
    )
    try:
        if _trade_journal is None:
            _trade_journal = TradeJournal()
        sa = _self_analysis_block(signal, _trade_journal, days=30, min_n=30)
        if sa:
            text += sa
    except Exception:
        pass
    try:
        text = HTMLValidator.validate_and_fix(text)
    except Exception:
        pass
    try:
        await progress.edit_text(text, parse_mode="HTML", reply_markup=get_main_keyboard())
    except Exception:
        await progress.edit_text(_strip_html(text), reply_markup=get_main_keyboard())

    # Save to journal as paper-trade
    try:
        if _trade_journal is None:
            _trade_journal = TradeJournal()
        _trade_journal.create_from_signal(signal, source="manual_button", chat_id=callback.message.chat.id if callback.message else None)
    except Exception as e:
        logging.debug("TradeJournal: failed to store trade: %s", e)


@router.message(Command("export_trades"))
async def cmd_export_trades(message: Message):
    """
    /export_trades YYYY-MM-DD YYYY-MM-DD
    Выгрузка сделок за период в XLSX.
    """
    parts = (message.text or "").split()
    if len(parts) < 3:
        await message.answer("Формат: /export_trades YYYY-MM-DD YYYY-MM-DD")
        return
    date_from, date_to = parts[1], parts[2]
    try:
        global _trade_journal
        if _trade_journal is None:
            _trade_journal = TradeJournal()
        out_path = export_trades_xlsx(journal=_trade_journal, date_from=date_from, date_to=date_to)
        from aiogram.types import FSInputFile

        await message.answer_document(FSInputFile(out_path), caption=f"Trades export {date_from} → {date_to}")
    except ModuleNotFoundError as e:
        if "openpyxl" in str(e):
            await message.answer(
                "❌ Для выгрузки XLSX нужен пакет <code>openpyxl</code>.\n\n"
                "Установите в активное окружение бота:\n"
                "<code>python -m pip install openpyxl</code>\n\n"
                "И перезапустите бота.",
                parse_mode="HTML",
            )
            return
        logging.error("export_trades failed: %s", e, exc_info=True)
        await message.answer(f"❌ export_trades error: {e}")
    except Exception as e:
        logging.error("export_trades failed: %s", e, exc_info=True)
        await message.answer(f"❌ export_trades error: {e}")


@router.message(Command("backfill_trades"))
async def cmd_backfill_trades(message: Message):
    """
    /backfill_trades YYYY-MM-DD YYYY-MM-DD
    Восстановить сделки из logs/signals.log за период.
    """
    parts = (message.text or "").split()
    if len(parts) < 3:
        await message.answer("Формат: /backfill_trades YYYY-MM-DD YYYY-MM-DD")
        return
    date_from, date_to = parts[1], parts[2]
    try:
        global _trade_journal
        if _trade_journal is None:
            _trade_journal = TradeJournal()
        added, skipped, errors = _trade_journal.backfill_from_signals_log(date_from=date_from, date_to=date_to)
        await message.answer(
            "✅ Backfill завершён.\n"
            f"Добавлено: <b>{added}</b>\n"
            f"Пропущено (дубликаты/нехватка данных): <b>{skipped}</b>\n"
            f"Ошибок парсинга: <b>{errors}</b>\n\n"
            "Дальше можете вызвать:\n"
            f"<code>/export_trades {date_from} {date_to}</code>",
            parse_mode="HTML",
        )
    except Exception as e:
        logging.error("backfill_trades failed: %s", e, exc_info=True)
        await message.answer(f"❌ backfill_trades error: {e}")


@router.message(Command("stats"))
async def cmd_stats(message: Message):
    """
    /stats [days]
    Self-analysis: краткая статистика по paper-trades из out/trades/trades.json.
    """
    parts = (message.text or "").split()
    days = 7
    if len(parts) >= 2:
        try:
            days = max(1, min(365, int(parts[1])))
        except Exception:
            days = 7

    global _trade_journal
    if _trade_journal is None:
        _trade_journal = TradeJournal()

    trades = _trade_journal.list_trades()
    if not trades:
        await message.answer("Пока нет сделок в журнале.")
        return

    from datetime import timezone, timedelta

    now = datetime.now(timezone.utc)
    dt_from = now - timedelta(days=days)

    def _parse_iso_safe(s: str | None) -> datetime | None:
        if not s:
            return None
        try:
            return datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None

    recent = []
    for tr in trades:
        opened = _parse_iso_safe(getattr(tr, "opened_at", None))
        if opened and opened >= dt_from:
            recent.append(tr)

    if not recent:
        await message.answer(f"Нет сделок за последние {days} дней.")
        return

    # В self-analysis считаем сделки с pnl(lev) > 100% как "эффективно закрытые",
    # даже если статус ещё open (ручная торговля + не всегда фиксируется закрытие).
    PNL_AUTO_CLOSED_THRESHOLD = 100.0
    virtual_closed = []
    open_trades = []
    closed = []
    for t in recent:
        st = getattr(t, "status", "")
        if st != "open":
            closed.append(t)
            continue
        pnl = getattr(t, "pnl_leveraged_pct", None)
        try:
            pnl_f = float(pnl) if pnl is not None else None
        except Exception:
            pnl_f = None
        if pnl_f is not None and pnl_f > PNL_AUTO_CLOSED_THRESHOLD:
            virtual_closed.append(t)
            closed.append(t)
        else:
            open_trades.append(t)

    pnls = [float(t.pnl_leveraged_pct) for t in closed if t.pnl_leveraged_pct is not None]
    wins = sum(1 for p in pnls if p > 0)
    losses = sum(1 for p in pnls if p <= 0)

    avg_pnl = (sum(pnls) / len(pnls)) if pnls else 0.0
    winrate = (wins / len(pnls) * 100.0) if pnls else 0.0

    maes = [float(t.mae_pct) for t in closed if t.mae_pct is not None]
    mfes = [float(t.mfe_pct) for t in closed if t.mfe_pct is not None]
    avg_mae = (sum(maes) / len(maes)) if maes else 0.0
    avg_mfe = (sum(mfes) / len(mfes)) if mfes else 0.0

    # Top symbols
    from collections import Counter

    sym_counts = Counter([t.symbol for t in recent if getattr(t, "symbol", None)])
    top_syms = sym_counts.most_common(5)
    top_syms_str = ", ".join([f"{sym} ({cnt})" for sym, cnt in top_syms]) if top_syms else "—"

    vc_note = f" (+{len(virtual_closed)} по pnl>100%)" if virtual_closed else ""
    text = (
        f"📈 <b>Stats</b> (последние {days}д)\n\n"
        f"• Всего: <b>{len(recent)}</b>\n"
        f"• Открытых: <b>{len(open_trades)}</b>\n"
        f"• Закрытых: <b>{len(closed)}</b>{vc_note}\n\n"
        f"• Win rate: <b>{winrate:.1f}%</b> (W={wins} / L={losses})\n"
        f"• Avg PnL (lev): <b>{avg_pnl:+.1f}%</b>\n"
        f"• Avg MAE: <b>{avg_mae:.2f}%</b>\n"
        f"• Avg MFE: <b>{avg_mfe:.2f}%</b>\n\n"
        f"• Top symbols: {top_syms_str}\n"
    )
    text = HTMLValidator.validate_and_fix(text)
    await message.answer(text, parse_mode="HTML")


@router.message(Command("trades_open"))
async def cmd_trades_open(message: Message):
    """
    /trades_open
    Список открытых paper-trades (для ручного контроля/самоанализа).
    """
    global _trade_journal
    if _trade_journal is None:
        _trade_journal = TradeJournal()
    open_trades = _trade_journal.iter_open_trades()
    if not open_trades:
        await message.answer("Открытых сделок нет.")
        return

    lines = ["📌 <b>Открытые сделки</b>\n"]
    for t in open_trades[:20]:
        lp = getattr(t, "last_price", None)
        pnl = getattr(t, "pnl_leveraged_pct", None)
        lp_s = f"{float(lp):.6f}" if lp is not None else "—"
        pnl_s = f"{float(pnl):+.1f}%" if pnl is not None else "—"
        lines.append(
            f"• <code>{t.trade_id}</code> <b>{t.symbol}</b> {t.direction} "
            f"| entry={t.entry_price:.6f} | last={lp_s} | pnl={pnl_s}"
        )
    if len(open_trades) > 20:
        lines.append(f"\n…и ещё {len(open_trades) - 20}")
    text = HTMLValidator.validate_and_fix("\n".join(lines))
    await message.answer(text, parse_mode="HTML")


@router.message(Command("trade_close"))
async def cmd_trade_close(message: Message):
    """
    /trade_close TRADE_ID EXIT_PRICE [status]
    status: closed | tp1_hit | failed (по умолчанию closed)
    """
    parts = (message.text or "").split()
    if len(parts) < 3:
        await message.answer("Формат: /trade_close TRADE_ID EXIT_PRICE [closed|tp1_hit|failed]")
        return
    trade_id = parts[1].strip()
    try:
        exit_price = float(parts[2])
    except Exception:
        await message.answer("EXIT_PRICE должен быть числом.")
        return
    status = (parts[3].strip() if len(parts) >= 4 else "closed").lower()
    if status not in {"closed", "tp1_hit", "failed"}:
        status = "closed"

    global _trade_journal
    if _trade_journal is None:
        _trade_journal = TradeJournal()
    trades = _trade_journal.list_trades()
    tr = next((x for x in trades if x.trade_id == trade_id), None)
    if not tr:
        await message.answer("Сделка не найдена.")
        return
    if tr.status != "open":
        await message.answer(f"Сделка уже не open (status={tr.status}).")
        return

    move = _signed_move_pct(tr.direction, float(tr.entry_price), float(exit_price))
    pnl_lev = move * float(tr.leverage)
    _trade_journal.close_trade(
        trade_id,
        status=status,
        exit_price=float(exit_price),
        pnl_leveraged_pct=float(pnl_lev),
        fail_reason=None if status != "failed" else "manual_close_failed",
    )

    text = (
        f"✅ Закрыто: <code>{trade_id}</code>\n"
        f"{tr.symbol} {tr.direction}\n"
        f"exit={exit_price:.6f} | pnl(lev)={pnl_lev:+.1f}%"
    )
    text = HTMLValidator.validate_and_fix(text)
    await message.answer(text, parse_mode="HTML")


async def main():
    """Главная функция запуска бота."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    )

    _setup_signals_file_logging()
    
    # Загружаем конфиг
    cfg = load_config()
    bot_token = cfg.bot_token
    
    if not bot_token:
        # Fallback: читаем из .env вручную
        env_path = Path(".env").resolve()
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip().lstrip("\ufeff")
                if line.startswith("TELEGRAM_BOT_TOKEN="):
                    bot_token = line.split("=", 1)[1].strip().strip('"').strip("'")
                    break
    
    assert bot_token, "TELEGRAM_BOT_TOKEN не найден в .env"
    
    # Создаём бота и диспетчер
    bot = Bot(token=bot_token)
    dp = Dispatcher()
    
    # Регистрируем роутер
    dp.include_router(router)
    
    auto_runner: SignalAutoRunner | None = None

    # Start trade tracker (paper trades)
    global _trade_journal, _trade_tracker, _bybit_client
    try:
        if _trade_journal is None:
            _trade_journal = TradeJournal()
        if _bybit_client is None:
            _bybit_client = BybitDataClient(
                api_key=os.getenv("BYBIT_API_KEY"),
                api_secret=os.getenv("BYBIT_API_SECRET"),
            )
        if _trade_tracker is None:
            _trade_tracker = TradeTracker(
                _bybit_client,
                _trade_journal,
                TrackerConfig(poll_interval_sec=60, fail_pnl_leveraged_pct=-150.0, close_on_tp1=True),
            )
            await _trade_tracker.start()
    except Exception as e:
        logging.warning("TradeTracker init failed: %s", e)
    news_watcher: TelegramNewsWatcher | None = None
    
    # Удаляем вебхуки и запускаем polling
    await bot.delete_webhook(drop_pending_updates=True)
    logging.info("🤖 Бот запущен! Нажмите Ctrl+C для остановки.")
    
    if cfg.signals.enabled:
        try:
            engine = await get_signal_engine(cfg)
            if cfg.signals.data.news_channel:
                news_watcher = TelegramNewsWatcher(
                    channel=cfg.signals.data.news_channel,
                    keywords=cfg.signals.data.telegram_keywords,
                )
            auto_runner = SignalAutoRunner(
                bot=bot,
                engine=engine,
                config=cfg.signals,
                output_chat=cfg.app.drafts_channel,
                news_watcher=news_watcher,
            )
            await auto_runner.start()
        except Exception as exc:
            logging.error("Не удалось запустить авто-сигналы: %s", exc, exc_info=True)
            if news_watcher:
                await news_watcher.close()
                news_watcher = None
    
    try:
        await dp.start_polling(bot)
    finally:
        if auto_runner:
            await auto_runner.stop()
    # WS ликвидаций останавливается внутри SignalEngine (если поднимался).
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())

