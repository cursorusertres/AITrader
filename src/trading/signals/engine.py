from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import List, Optional, Tuple, Dict

import pandas as pd

from src.config import SignalsConfig
from src.trading.data_clients import BybitDataClient, CoinalyzeClient
from src.trading.features import FeatureBuilder, FeatureBundle
from src.trading.models import TradingSignal
from src.trading.watchers import NewsPulse
from src.indicators.tech import find_support_resistance_levels
from src.indicators.structures import _swing_highs, _swing_lows, detect_bos
from src.indicators.professional import (
    calculate_volume_profile,
    find_psychological_levels,
    find_strong_support_resistance,
    find_order_blocks,
    analyze_trading_session,
    get_upcoming_events,
    estimate_liquidation_levels,
    VolumeProfile,
    PsychologicalLevels,
    OrderBlock,
    OrderBlockAnalysis,
    SessionInfo,
    LiquidationAnalysis,
)
from src.trading.order_flow import OrderFlowAnalyzer, OrderFlowMetrics
from src.trading.watchers.liquidations_ws import BybitLiquidationsWS
from src.trading.watchers.fear_greed import FearGreedClient, FearGreedValue


# ==================== ТОП-100 МОНЕТ ПО КАПИТАЛИЗАЦИИ ====================
# Только эти монеты используются для сигналов (никаких щитков!)
TOP_100_COINS = {
    # Топ-10
    "BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT",
    "ADAUSDT", "DOGEUSDT", "TRXUSDT", "AVAXUSDT", "LINKUSDT",
    # 11-25
    "TONUSDT", "DOTUSDT", "MATICUSDT", "SHIBUSDT", "LTCUSDT",
    "BCHUSDT", "ICPUSDT", "ATOMUSDT", "UNIUSDT", "XLMUSDT",
    "NEARUSDT", "APTUSDT", "FILUSDT", "ETCUSDT", "ARBUSDT",
    # 26-50
    "IMXUSDT", "OPUSDT", "VETUSDT", "HBARUSDT", "INJUSDT",
    "MKRUSDT", "GRTUSDT", "THETAUSDT", "FTMUSDT", "RNDRUSDT",
    "ALGOUSDT", "AAVEUSDT", "FLOWUSDT", "EOSUSDT", "XTZUSDT",
    "SANDUSDT", "MANAUSDT", "AXSUSDT", "QNTUSDT", "SNXUSDT",
    "CHZUSDT", "MINAUSDT", "NEOUSDT", "CRVUSDT", "ZILUSDT",
    # 51-75
    "APEUSDT", "ENAUSDT", "GALAUSDT", "WOOUSDT", "EGLDUSDT",
    "STXUSDT", "KAVAUSDT", "CFXUSDT", "CAKEUSDT", "GMXUSDT",
    "PERPUSDT", "DYDXUSDT", "COMPUSDT", "1INCHUSDT", "LRCUSDT",
    "ENJUSDT", "BATUSDT", "YFIUSDT", "ZECUSDT", "DASHUSDT",
    "IOTAUSDT", "WAVESUSDT", "KSMUSDT", "ANKRUSDT", "SKLUSDT",
    # 76-100
    "SUSHIUSDT", "CELOUSDT", "BANDUSDT", "STORJUSDT", "ONTUSDT",
    "OCEANUSDT", "RENUSDT", "KNCUSDT", "BALUSDT", "UMAUSDT",
    "RUNEUSDT", "LDOUSDT", "SEIUSDT", "SUIUSDT", "TIAUSDT",
    "JUPUSDT", "WLDUSDT", "PENDLEUSDT", "JTOUSDT", "WUSDT",
    "BLURUSDT", "ORDIUSDT", "FETUSDT", "AGIXUSDT", "AIUSDT",
}


@dataclass
class CandidateScore:
    symbol: str
    score: float
    signal: TradingSignal


@dataclass
class MultiTimeframeAnalysis:
    """Глубокий анализ по всем таймфреймам"""
    trends: Dict[str, str]  # {timeframe: trend}
    adx_values: Dict[str, float]
    rsi_values: Dict[str, float]
    ema_positions: Dict[str, str]
    volume_spikes: Dict[str, bool]
    atr_values: Dict[str, float]


class SignalEngine:
    """
    Глубокий движок анализа: полноценный фундаментальный и технический анализ,
    анализ смарт-мани, мультитаймфрейм анализ. ВСЕГДА выдает сигнал.
    """
    
    # Кэш последних выданных сигналов для разнообразия
    _recent_signals: List[Tuple[str, datetime]] = []  # (symbol, timestamp)
    _DIVERSITY_WINDOW_HOURS = 2  # Не повторять символ в течение 2 часов

    def __init__(
        self,
        config: SignalsConfig,
        bybit_client: BybitDataClient,
        feature_builder: Optional[FeatureBuilder] = None,
        coinalyze_client: Optional[CoinalyzeClient] = None,
    ) -> None:
        self.config = config
        self.bybit = bybit_client
        self.features = feature_builder or FeatureBuilder(min_history=200)
        # Отдельный builder для MTF с меньшими требованиями (50 свечей достаточно для тренда)
        self.features_mtf = FeatureBuilder(min_history=50)
        self.coinalyze = coinalyze_client
        self._heavy_semaphore = asyncio.Semaphore(6)  # ограничиваем одновременные "тяжёлые" анализы
        self._liq_ws: Optional[BybitLiquidationsWS] = None
        # Fear & Greed Index — market regime (feature-flag)
        self._fng: FearGreedClient | None = None
        self._fng_value: FearGreedValue | None = None
        if getattr(self.config, "features", None) and self.config.features.use_fear_greed:
            try:
                self._fng = FearGreedClient()
            except Exception:
                self._fng = None

    async def _ensure_liquidations_ws(self) -> Optional[BybitLiquidationsWS]:
        """Ленивая инициализация WS ликвидаций (public)."""
        try:
            if not getattr(self.config, "features", None) or not getattr(self.config.features, "use_liquidations_ws", False):
                return None
            if self._liq_ws is None:
                self._liq_ws = BybitLiquidationsWS()
                await self._liq_ws.start()
            return self._liq_ws
        except Exception as e:
            logging.debug("LiquidationsWS init failed: %s", e)
            return None

    async def scan_market(
        self,
        news_pulses: Optional[List[NewsPulse]] = None,
        allow_forced: bool = False,
        *,
        allow_low_confidence: bool = False,
    ) -> Optional[TradingSignal]:
        """
        Сканирует рынок и возвращает лучший сигнал.
        
        Args:
            news_pulses: Список новостных импульсов
            allow_forced: Backward-compatible флаг.
                Если True:
                - разрешает вернуть лучший сигнал даже если он ниже порога min_confidence
                - и (дополнительно) разрешает форсированный сигнал если кандидатов нет
            allow_low_confidence: Если True, возвращает лучший сигнал даже если score ниже порога,
                НО НЕ создаёт форсированный сигнал при отсутствии кандидатов.
        """
        run_started = time.perf_counter()
        phase1_started = run_started

        try:
            all_instruments = await self.bybit.fetch_top_instruments(
                max_pairs=200,  # Берём больше, потом фильтруем
                min_volume_usdt=self.config.watchlist.min_volume_24h_usdt,
            )
        except Exception as e:
            total_ms = int((time.perf_counter() - run_started) * 1000)
            logging.error("SignalEngine: Bybit fetch_top_instruments failed: %s", e)
            logging.info(
                "SIGNAL_RUN_METRICS %s",
                json.dumps(
                    {
                        "duration_ms": total_ms,
                        "phase1_bybit_ms": total_ms,
                        "phase2_coinalyze_ms": 0,
                        "phase3_selection_ms": 0,
                        "symbols_evaluated": 0,
                        "heavy_processed": 0,
                        "candidates_count": 0,
                        "top_rejects": [{"reason": "bybit_unavailable", "count": 1}],
                        "best_score": None,
                        "threshold": float(self.config.thresholds.min_confidence),
                        "forced_used": False,
                    },
                    ensure_ascii=False,
                ),
            )
            return None
        
        # ⚡ ФИЛЬТР: только топ-100 монет по капитализации (никаких щитков!)
        instruments = [
            inst for inst in all_instruments 
            if inst.symbol in TOP_100_COINS
        ][:self.config.watchlist.max_pairs]
        
        logging.info(f"SignalEngine: отфильтровано {len(instruments)} топ-монет из {len(all_instruments)} доступных")
        
        if not instruments:
            logging.warning("SignalEngine: no TOP-100 instruments found on Bybit")
            return None

        # ──────────────────────────────────────────────────────────
        # FAST PREFILTER (дешёвые данные) → heavy только top-K
        # Цель: уменьшить rate/timeouts и "MTF insufficient" из-за перегруза.
        # Скорость не самоцель, но качество/полнота данных выше при меньшем числе параллельных heavy задач.
        # ──────────────────────────────────────────────────────────
        prefilter_top_k = min(15, max(8, int(self.config.watchlist.max_pairs // 3)))  # дефолт ~10–15
        prefiltered = await self._fast_prefilter(instruments, top_k=prefilter_top_k)

        # WS ликвидаций: подписываемся на heavy_processed символы (если включено).
        liq_ws = await self._ensure_liquidations_ws()
        if liq_ws:
            try:
                await liq_ws.set_symbols([i.symbol for i in prefiltered])
            except Exception:
                pass

        # Fear & Greed Index — market regime (не сигнал входа)
        if self._fng:
            try:
                self._fng_value = await self._fng.fetch_latest()
            except Exception:
                self._fng_value = None


        logging.info(
            f"SignalEngine: 🔍 Deep analysis: evaluated={len(instruments)} heavy_processed={len(prefiltered)} "
            f"(top_k={prefilter_top_k})"
        )

        reject_reasons: Dict[str, str] = {}

        async def _eval(sym: str, relaxed_eval: bool = False):
            try:
                res = await self._evaluate_symbol_deep(
                    sym,
                    news_pulses=news_pulses,
                    relaxed=relaxed_eval,
                    reject_map=reject_reasons,
                )
                return (sym, res)
            except Exception as e:
                reject_reasons[sym] = f"exception:{type(e).__name__}"
                return (sym, e)

        tasks = [_eval(inst.symbol, relaxed_eval=False) for inst in prefiltered]
        results = await asyncio.gather(*tasks, return_exceptions=False)

        candidates: List[CandidateScore] = []
        for sym, result in results:
            if isinstance(result, Exception):
                logging.debug("SignalEngine symbol task failed (%s): %s", sym, result)
                continue
            if result:
                candidates.append(result)
            else:
                reject_reasons.setdefault(sym, "unknown")

        total_rejected = len(prefiltered) - len(candidates)
        logging.info(
            f"SignalEngine: evaluated {len(instruments)} symbols → heavy_processed {len(prefiltered)} → "
            f"{len(candidates)} candidates, {total_rejected} rejected (heavy stage)"
        )
        
        if not candidates:
            logging.warning("SignalEngine: NO CANDIDATES - trying relaxed filters...")
            # Пробуем с ослабленными фильтрами
            tasks_relaxed = [_eval(inst.symbol, relaxed_eval=True) for inst in prefiltered[:10]]
            results_relaxed = await asyncio.gather(*tasks_relaxed, return_exceptions=False)
            for sym, result in results_relaxed:
                if isinstance(result, Exception):
                    continue
                if result:
                    candidates.append(result)
                else:
                    reject_reasons.setdefault(sym, "unknown_relaxed")

        phase1_ms = int((time.perf_counter() - phase1_started) * 1000)

        # ═══════════════════════════════════════════════════════════
        # ФАЗА 2: Coinalyze метрики только для топ-10 кандидатов
        # Это экономит ~80% запросов к API
        # ═══════════════════════════════════════════════════════════
        phase2_started = time.perf_counter()
        if candidates and self.coinalyze:
            # Сортируем по score и берем топ-10
            top_candidates = sorted(candidates, key=lambda c: c.score, reverse=True)[:10]
            logging.info(f"SignalEngine: 🔬 Фаза 2 - Coinalyze анализ для топ-{len(top_candidates)} кандидатов")
            
            async def enrich_with_coinalyze(candidate: CandidateScore) -> CandidateScore:
                """Обогащаем кандидата данными Coinalyze и пересчитываем score."""
                try:
                    coinalyze_metrics = await self.coinalyze.fetch_metrics(candidate.symbol)
                    if coinalyze_metrics:
                        # Сохраняем метрики
                        if candidate.signal.raw is None:
                            candidate.signal.raw = {}
                        candidate.signal.raw["coinalyze"] = coinalyze_metrics
                        
                        # Бонусы/штрафы от Coinalyze
                        score_delta = 0.0
                        
                        # OI speed
                        oi_speed = float(coinalyze_metrics.get("oi_speed", 0.0))
                        if "Long" in candidate.signal.direction and oi_speed > 2:
                            score_delta += 3
                        elif "Short" in candidate.signal.direction and oi_speed < -2:
                            score_delta += 3
                        
                        # Ликвидации: НЕ используем как триггер и не даём бонус за "много ликвидаций".
                        # Дальше это учитывается как risk/regime modifier в scoring (WS или fallback Coinalyze).
                        
                        # L/S ratio
                        ls_ratio = coinalyze_metrics.get("long_short_ratio")
                        if ls_ratio:
                            if "Long" in candidate.signal.direction and ls_ratio < 0.9:
                                score_delta += 2
                            elif "Short" in candidate.signal.direction and ls_ratio > 1.1:
                                score_delta += 2
                        
                        candidate.score = min(100, candidate.score + score_delta)
                        candidate.signal.confidence = candidate.score
                        
                        logging.debug(f"Coinalyze enriched {candidate.symbol}: +{score_delta:.1f} -> {candidate.score:.1f}")
                except Exception as e:
                    logging.debug(f"Coinalyze enrichment failed for {candidate.symbol}: {e}")
                
                return candidate
            
            # Запускаем обогащение для топ-кандидатов (параллельно, но с rate limiting в клиенте)
            enriched_tasks = [enrich_with_coinalyze(c) for c in top_candidates]
            enriched_results = await asyncio.gather(*enriched_tasks, return_exceptions=True)
            
            # Обновляем кандидатов
            enriched_candidates = []
            for result in enriched_results:
                if isinstance(result, Exception):
                    logging.debug(f"Coinalyze enrichment task failed: {result}")
                    continue
                enriched_candidates.append(result)
            
            # Заменяем топ-кандидатов обогащёнными версиями
            remaining_candidates = [c for c in candidates if c not in top_candidates]
            candidates = enriched_candidates + remaining_candidates
        phase2_ms = int((time.perf_counter() - phase2_started) * 1000)

        # Если все еще нет кандидатов - создаем форсированный сигнал только если разрешено
        # allow_low_confidence НЕ включает создание forced-сигнала.
        if not candidates:
            if allow_forced:
                logging.warning("SignalEngine: КРИТИЧНО - создаем форсированный сигнал на основе топ-монеты")
                # Выбираем случайный символ из топ-5 по волатильности (только из TOP-100!)
                import random
                top_symbols = [
                    inst.symbol for inst in instruments[:10] 
                    if inst.symbol in TOP_100_COINS
                ][:5]
                random.shuffle(top_symbols)  # Перемешиваем для разнообразия
                
                for best_symbol in top_symbols:
                    logging.info(f"SignalEngine: {best_symbol} → создание форсированного сигнала...")
                    forced_signal = await self._create_forced_signal(best_symbol, news_pulses)
                    if forced_signal:
                        logging.info(f"SignalEngine: ✅ FORCED SIGNAL - {best_symbol}")
                        total_ms = int((time.perf_counter() - run_started) * 1000)
                        top_rej = Counter(reject_reasons.values()).most_common(5)
                        logging.info(
                            "SIGNAL_RUN_METRICS %s",
                            json.dumps(
                                {
                                    "duration_ms": total_ms,
                                    "phase1_bybit_ms": phase1_ms,
                                    "phase2_coinalyze_ms": phase2_ms,
                                    "phase3_selection_ms": 0,
                                    "symbols_evaluated": len(instruments),
                                    "heavy_processed": len(prefiltered),
                                    "candidates_count": 0,
                                    "top_rejects": [{"reason": r, "count": c} for r, c in top_rej],
                                    "best_score": None,
                                    "threshold": float(self.config.thresholds.min_confidence),
                                    "forced_used": True,
                                },
                                ensure_ascii=False,
                            ),
                        )
                        return forced_signal
                
                logging.error("SignalEngine: КРИТИЧНО - не удалось создать даже форсированный сигнал!")
            else:
                logging.info("SignalEngine: нет кандидатов с достаточной уверенностью (allow_forced=False)")
            total_ms = int((time.perf_counter() - run_started) * 1000)
            top_rej = Counter(reject_reasons.values()).most_common(5)
            logging.info(
                "SIGNAL_RUN_METRICS %s",
                json.dumps(
                    {
                        "duration_ms": total_ms,
                        "phase1_bybit_ms": phase1_ms,
                        "phase2_coinalyze_ms": phase2_ms,
                        "phase3_selection_ms": 0,
                        "symbols_evaluated": len(instruments),
                        "heavy_processed": len(prefiltered),
                        "candidates_count": 0,
                        "top_rejects": [{"reason": r, "count": c} for r, c in top_rej],
                        "best_score": None,
                        "threshold": float(self.config.thresholds.min_confidence),
                        "forced_used": False,
                    },
                    ensure_ascii=False,
                ),
            )
            return None

        phase3_started = time.perf_counter()
        self._log_diagnostics(candidates)

        # Очищаем старые записи из кэша разнообразия
        now = datetime.now(timezone.utc)
        SignalEngine._recent_signals = [
            (sym, ts) for sym, ts in SignalEngine._recent_signals
            if (now - ts).total_seconds() < self._DIVERSITY_WINDOW_HOURS * 3600
        ]
        
        # Штрафуем недавно выданные символы
        recent_symbols = {sym for sym, _ in SignalEngine._recent_signals}
        for candidate in candidates:
            if candidate.symbol in recent_symbols:
                candidate.score -= 30  # Штраф -30 за повторение
                logging.info(f"SignalEngine: {candidate.symbol} 🔄 штраф -30 за недавнее использование")

        # Выбираем лучший сигнал
        best = max(candidates, key=lambda c: c.score)
        logging.info(f"SignalEngine: ✅ SIGNAL FOUND - {best.symbol} score={best.score:.1f} (порог={self.config.thresholds.min_confidence})")
        
        # Если score ниже порога и не разрешены форсированные - не возвращаем
        if best.score < self.config.thresholds.min_confidence:
            if allow_forced or allow_low_confidence:
                # Разрешены форсированные - добавляем предупреждение и возвращаем
                best.signal.reasoning.insert(0, f"⚠️ Низкая уверенность ({best.score:.0f}%)")
                # Записываем в кэш разнообразия
                SignalEngine._recent_signals.append((best.symbol, datetime.now(timezone.utc)))
                total_ms = int((time.perf_counter() - run_started) * 1000)
                phase3_ms = int((time.perf_counter() - phase3_started) * 1000)
                top_rej = Counter(reject_reasons.values()).most_common(5)
                logging.info(
                    "SIGNAL_RUN_METRICS %s",
                    json.dumps(
                        {
                            "duration_ms": total_ms,
                            "phase1_bybit_ms": phase1_ms,
                            "phase2_coinalyze_ms": phase2_ms,
                            "phase3_selection_ms": phase3_ms,
                            "symbols_evaluated": len(instruments),
                            "heavy_processed": len(prefiltered),
                            "candidates_count": len(candidates),
                            "top_rejects": [{"reason": r, "count": c} for r, c in top_rej],
                            "best_score": float(best.score),
                            "threshold": float(self.config.thresholds.min_confidence),
                            "forced_used": bool(allow_forced),
                            "low_confidence_used": bool(allow_low_confidence),
                        },
                        ensure_ascii=False,
                    ),
                )
                return best.signal
            else:
                # Не разрешены форсированные - не возвращаем сигнал с низкой уверенностью
                logging.info(f"SignalEngine: лучший сигнал имеет низкую уверенность ({best.score:.1f} < {self.config.thresholds.min_confidence}), allow_forced=False")
                total_ms = int((time.perf_counter() - run_started) * 1000)
                phase3_ms = int((time.perf_counter() - phase3_started) * 1000)
                top_rej = Counter(reject_reasons.values()).most_common(5)
                logging.info(
                    "SIGNAL_RUN_METRICS %s",
                    json.dumps(
                        {
                            "duration_ms": total_ms,
                            "phase1_bybit_ms": phase1_ms,
                            "phase2_coinalyze_ms": phase2_ms,
                            "phase3_selection_ms": phase3_ms,
                            "symbols_evaluated": len(instruments),
                            "heavy_processed": len(prefiltered),
                            "candidates_count": len(candidates),
                            "top_rejects": [{"reason": r, "count": c} for r, c in top_rej],
                            "best_score": float(best.score),
                            "threshold": float(self.config.thresholds.min_confidence),
                            "forced_used": False,
                        },
                        ensure_ascii=False,
                    ),
                )
                return None
        
        # Записываем в кэш разнообразия для предотвращения повторов
        SignalEngine._recent_signals.append((best.symbol, datetime.now(timezone.utc)))
        logging.info(f"SignalEngine: {best.symbol} добавлен в кэш разнообразия на {self._DIVERSITY_WINDOW_HOURS}ч")

        total_ms = int((time.perf_counter() - run_started) * 1000)
        phase3_ms = int((time.perf_counter() - phase3_started) * 1000)
        top_rej = Counter(reject_reasons.values()).most_common(5)
        logging.info(
            "SIGNAL_RUN_METRICS %s",
            json.dumps(
                {
                    "duration_ms": total_ms,
                    "phase1_bybit_ms": phase1_ms,
                    "phase2_coinalyze_ms": phase2_ms,
                    "phase3_selection_ms": phase3_ms,
                    "symbols_evaluated": len(instruments),
                    "heavy_processed": len(prefiltered),
                    "candidates_count": len(candidates),
                    "top_rejects": [{"reason": r, "count": c} for r, c in top_rej],
                    "best_score": float(best.score),
                    "threshold": float(self.config.thresholds.min_confidence),
                    "forced_used": False,
                },
                ensure_ascii=False,
            ),
        )

        return best.signal

    async def _evaluate_symbol_deep(
        self, 
        symbol: str, 
        news_pulses: Optional[List[NewsPulse]],
        relaxed: bool = False,
        reject_map: Optional[Dict[str, str]] = None,
    ) -> Optional[CandidateScore]:
        """
        Глубокий анализ символа:
        - Мультитаймфрейм анализ (15m, 1h, 4h, 1d)
        - Анализ смарт-мани (OI, funding, long/short)
        - Новостной фон
        - Фундаментальные показатели
        
        ОПТИМИЗИРОВАНО: 
        - Параллельная загрузка данных
        - Кэширование между этапами (без дублирования запросов)
        """
        # Ограничиваем одновременные heavy анализы, чтобы не "утопить" сеть/лимиты.
        async with self._heavy_semaphore:
            return await self._evaluate_symbol_deep_inner(symbol, news_pulses=news_pulses, relaxed=relaxed, reject_map=reject_map)

    async def _evaluate_symbol_deep_inner(
        self,
        symbol: str,
        news_pulses: Optional[List[NewsPulse]],
        relaxed: bool = False,
        reject_map: Optional[Dict[str, str]] = None,
    ) -> Optional[CandidateScore]:
        logging.info(f"SignalEngine: {symbol} → 🔬 Глубокий анализ...")
        
        try:
            # ОПТИМИЗАЦИЯ: Параллельно запускаем MTF анализ, Smart Money и Order Flow
            timeframes = self._get_mtf_timeframes()
            
            # Запускаем три основных анализа параллельно
            mtf_task = self._analyze_multitimeframes(symbol, timeframes)
            smart_money_task = self._analyze_smart_money(symbol)
            order_flow_task = self._analyze_order_flow(symbol)
            
            mtf_analysis, smart_money, order_flow = await asyncio.gather(
                mtf_task, smart_money_task, order_flow_task
            )
            
            if not mtf_analysis:
                logging.info(f"SignalEngine: {symbol} ❌ недостаточно данных для MTF анализа")
                if reject_map is not None:
                    reject_map[symbol] = "mtf_insufficient"
                return None
            
            # Новостной фон (не требует I/O)
            news_score, news_note, news_pulse = self._news_score(symbol, news_pulses)
            if news_pulse:
                logging.info(f"SignalEngine: {symbol} 📰 news_pulse: {news_pulse.sentiment}/{news_pulse.category} от {news_pulse.source}")
            else:
                logging.debug(f"SignalEngine: {symbol} 📰 нет значимых новостей")
            
            # Получаем features для primary TF, ИСПОЛЬЗУЯ КЭШ свечей и smart money!
            primary_tf = self.config.multi_timeframes.primary
            candles_cache = getattr(mtf_analysis, 'candles_cache', None)
            primary_features = await self._get_features_for_timeframe(
                symbol, 
                primary_tf,
                candles_cache=candles_cache,
                smart_money_cache=smart_money,
            )
            
            if not primary_features:
                logging.info(f"SignalEngine: {symbol} ❌ не удалось получить features для {primary_tf}")
                if reject_map is not None:
                    reject_map[symbol] = "features_missing"
                return None

            # ──────────────────────────────────────────────────────────
            # Trade constructor constraints (жёсткие правила):
            # Leverage: 20–50, но не выше maxLeverage по инструменту.
            # Если maxLeverage < 20 — пропускаем символ (не подходит под правила).
            # ──────────────────────────────────────────────────────────
            cfg_lev = int(self.config.leverage)
            cfg_lev = max(20, min(50, cfg_lev))
            max_lev = await self.bybit.fetch_max_leverage(symbol)
            leverage_eff = cfg_lev
            if max_lev is not None:
                leverage_eff = min(leverage_eff, int(max_lev))
            if leverage_eff < 20:
                logging.info(f"SignalEngine: {symbol} ❌ maxLeverage={max_lev} < 20 (правило leverage 20–50)")
                if reject_map is not None:
                    reject_map[symbol] = "max_leverage_lt_20"
                return None

            # Position size clamp 10–20%
            position_pct_eff = float(self.config.position_pct)
            position_pct_eff = max(10.0, min(20.0, position_pct_eff))

            # Сохраняем в raw для использования при построении сигнала/форматировании
            if primary_features.raw is None:
                primary_features.raw = {}
            primary_features.raw["leverage_eff"] = leverage_eff
            primary_features.raw["position_pct_eff"] = position_pct_eff

            # WS ликвидаций (risk/regime): берём метрики 1m/5m/15m, если доступно.
            if getattr(self.config, "features", None) and getattr(self.config.features, "use_liquidations_ws", False):
                liq_ws = await self._ensure_liquidations_ws()
                if liq_ws:
                    try:
                        ws_metrics = await liq_ws.get_metrics(symbol)
                        if ws_metrics:
                            primary_features.raw["liq_ws"] = ws_metrics
                    except Exception:
                        pass
            # Fear & Greed value (market regime)
            primary_features.raw["fear_greed"] = self._fng_value
            
            # ═══════════════════════════════════════════════════════════
            # ПРОФЕССИОНАЛЬНЫЙ АНАЛИЗ: Order Blocks, Sessions, Liquidations
            # ═══════════════════════════════════════════════════════════
            
            # 4a. Order Blocks — зоны институционального интереса
            order_blocks = None
            try:
                order_blocks = find_order_blocks(primary_features.df, lookback=100, min_move_pct=1.5)
                if order_blocks.nearest_bullish or order_blocks.nearest_bearish:
                    logging.debug(f"📦 {symbol} Order Blocks: bull={order_blocks.nearest_bullish}, bear={order_blocks.nearest_bearish}")
            except Exception as e:
                logging.debug(f"Order Blocks failed for {symbol}: {e}")
            
            # 4b. Session Analysis — учитываем время торговли
            session_info = analyze_trading_session()
            upcoming_events = get_upcoming_events(hours_ahead=4)
            
            if session_info.recommended_action == "avoid":
                logging.info(f"SignalEngine: {symbol} ⚠️ сессия не рекомендована для торговли: {session_info.notes}")
                # Не отклоняем, но снизим score
            
            if upcoming_events:
                for event in upcoming_events[:2]:
                    if event.impact == "high" and event.hours_until < 1:
                        logging.info(f"SignalEngine: {symbol} ⚠️ важное событие через {event.hours_until:.1f}ч: {event.name}")
            
            # 4c. Liquidation Levels — магниты для цены
            liq_analysis = None
            try:
                recent_high = primary_features.df["high"].tail(50).max()
                recent_low = primary_features.df["low"].tail(50).min()
                current_price = float(primary_features.df["close"].iloc[-1])
                
                liq_analysis = estimate_liquidation_levels(
                    current_price=current_price,
                    recent_high=recent_high,
                    recent_low=recent_low,
                    funding_rate=smart_money.get("funding_rate"),
                    long_short_ratio=smart_money.get("long_short_ratio")
                )
                
                if liq_analysis.bias != "neutral":
                    logging.debug(f"💧 {symbol} Liquidation bias: {liq_analysis.bias}")
            except Exception as e:
                logging.debug(f"Liquidation analysis failed for {symbol}: {e}")
            
            # Сохраняем все данные для scoring
            if primary_features.raw is None:
                primary_features.raw = {}
            primary_features.raw["mtf_analysis"] = mtf_analysis
            primary_features.raw["smart_money"] = smart_money
            primary_features.raw["order_flow"] = order_flow
            primary_features.raw["news_score"] = news_score
            primary_features.raw["news_pulse"] = news_pulse
            primary_features.raw["oi_history"] = smart_money.get("oi_history", [])
            primary_features.raw["order_blocks"] = order_blocks
            primary_features.raw["session_info"] = session_info
            primary_features.raw["upcoming_events"] = upcoming_events
            primary_features.raw["liq_analysis"] = liq_analysis
            
            # 5. Строим сигнал с учетом всех данных + НОВОСТИ + PRO ANALYSIS
            news_data = (news_score, news_note, news_pulse)
            signal = self._build_signal_deep(
                symbol, primary_features, mtf_analysis, smart_money, relaxed,
                news_data=news_data,
                order_blocks=order_blocks,
                session_info=session_info,
                liq_analysis=liq_analysis,
                reject_map=reject_map,
            )
            
            if not signal:
                if reject_map is not None:
                    reject_map.setdefault(symbol, "build_signal_failed")
                return None
            
            # 6. Coinalyze метрики — ОТЛОЖЕНЫ до фазы 2 (топ-кандидаты)
            # Не запрашиваем для каждого символа, это делается в scan_market после первичной фильтрации
            coinalyze_metrics: Optional[dict] = None
            
            # 7. Scoring с учетом всех факторов (без Coinalyze на этом этапе)
            score = self._score_signal_deep(primary_features, signal, mtf_analysis, smart_money, news_score, coinalyze_metrics)
            
            logging.info(f"SignalEngine: {symbol} ✅ CANDIDATE | score={score:.1f} | {signal.direction}")
            return CandidateScore(symbol=symbol, score=score, signal=signal)
            
        except Exception as exc:
            logging.info(f"SignalEngine: {symbol} ❌ exception in deep evaluation: {exc}")
            if reject_map is not None:
                reject_map[symbol] = f"exception:{type(exc).__name__}"
            import traceback
            logging.debug(traceback.format_exc())
            return None

    def _get_mtf_timeframes(self) -> List[str]:
        """
        Возвращает список таймфреймов для MTF анализа, управляемый конфигом.
        Используем:
        - signals.multi_timeframes.primary (всегда включаем)
        - signals.multi_timeframes.confirmations (0+)

        Fallback (чтобы не сломать существующее поведение): ["15m","1h","4h","1d"].
        """
        default = ["15m", "1h", "4h", "1d"]
        try:
            primary = str(getattr(self.config.multi_timeframes, "primary", "") or "").strip()
            confirmations = list(getattr(self.config.multi_timeframes, "confirmations", []) or [])
            items: List[str] = []
            # confirmations first (обычно это "подтверждения"), затем primary
            for tf in confirmations:
                s = str(tf or "").strip()
                if not s:
                    continue
                if s not in items:
                    items.append(s)
            if primary:
                if primary not in items:
                    items.append(primary)
            # Минимальная валидация
            if not items:
                return default
            # По опыту: слишком большой список может перегрузить сеть. Мягкий лимит.
            # Не режем агрессивно: оставляем максимум 6 TF.
            return items[:6]
        except Exception:
            return default

    async def _fast_prefilter(self, instruments: List, top_k: int = 12):
        """
        Дешёвый prefilter:
        - берём уже доступные данные из tickers (turnover/price)
        - добавляем грубую волатильность по одному таймфрейму (primary) на короткой истории

        Возвращает список инструментов (оригинальные объекты) в порядке убывания prefilter-score.
        """
        # Всегда держим BTC/ETH в heavy (если есть в списке), чтобы они не "пропадали".
        majors = {"BTCUSDT", "ETHUSDT"}

        primary_tf = self.config.multi_timeframes.primary
        limit = 120  # достаточно для грубой оценки волатильности

        async def calc_fast_score(inst):
            sym = getattr(inst, "symbol", "")
            turnover = float(getattr(inst, "turnover_24h", 0.0) or 0.0)
            # Базовый скор из ликвидности
            score = 0.0
            if turnover > 0:
                import math
                score += min(20.0, math.log10(turnover + 1) * 4.0)  # 0..~20

            # Грубая волатильность (ATR% упрощённо)
            atr_pct = 0.0
            try:
                candles = await self.bybit.fetch_ohlcv(sym, interval=primary_tf, limit=limit)
                if candles and len(candles) >= 20:
                    highs = [c["high"] for c in candles[-20:]]
                    lows = [c["low"] for c in candles[-20:]]
                    closes = [c["close"] for c in candles[-20:]]
                    last_close = float(closes[-1]) if closes else 0.0
                    if last_close > 0:
                        # very rough ATR proxy: mean(high-low) over last 14 bars
                        tr = [(h - l) for h, l in zip(highs[-14:], lows[-14:])]
                        atr = sum(tr) / max(1, len(tr))
                        atr_pct = (atr / last_close) * 100.0
                        score += min(15.0, atr_pct * 2.0)  # 0..15
            except Exception:
                # если не смогли — оставляем только liquidity score
                pass

            # Небольшой бонус мажорам, чтобы не терялись из-за prefilter
            if sym in majors:
                score += 8.0

            return (inst, score, atr_pct)

        # Ограничиваем параллельность prefilter, т.к. он тоже ходит за свечами.
        sem = asyncio.Semaphore(10)

        async def wrapped(inst):
            async with sem:
                return await calc_fast_score(inst)

        results = await asyncio.gather(*[wrapped(i) for i in instruments], return_exceptions=True)
        scored = []
        for r in results:
            if isinstance(r, Exception):
                continue
            scored.append(r)

        scored.sort(key=lambda x: x[1], reverse=True)
        selected = [inst for inst, _, _ in scored[: max(1, int(top_k))]]

        # Гарантируем наличие BTC/ETH если они есть в instruments.
        present = {getattr(i, "symbol", "") for i in selected}
        for inst in instruments:
            sym = getattr(inst, "symbol", "")
            if sym in majors and sym not in present:
                selected.insert(0, inst)
                present.add(sym)

        # Урезаем до top_k после вставки мажоров.
        return selected[: max(1, int(top_k))]

    async def _analyze_multitimeframes(
        self, 
        symbol: str, 
        timeframes: List[str],
        candles_cache: Optional[Dict[str, List]] = None
    ) -> Optional[MultiTimeframeAnalysis]:
        """
        Глубокий мультитаймфрейм анализ.
        
        ОПТИМИЗИРОВАНО: параллельная загрузка всех таймфреймов.
        
        Args:
            symbol: Торговый символ
            timeframes: Список таймфреймов для анализа
            candles_cache: Опциональный кэш свечей (чтобы не загружать дважды)
        """
        trends = {}
        adx_values = {}
        rsi_values = {}
        ema_positions = {}
        volume_spikes = {}
        atr_values = {}
        
        # Инициализируем кэш если не передан
        if candles_cache is None:
            candles_cache = {}
        
        # ПАРАЛЛЕЛЬНАЯ загрузка всех таймфреймов
        async def fetch_tf_candles(tf: str) -> Tuple[str, Optional[List]]:
            if tf in candles_cache:
                return (tf, candles_cache[tf])
            try:
                limit = 200 if tf == "1d" else 400
                candles = await self.bybit.fetch_ohlcv(symbol, interval=tf, limit=limit)
                return (tf, candles)
            except Exception as e:
                logging.debug(f"SignalEngine: {symbol} - {tf} fetch failed: {e}")
                return (tf, None)
        
        # Запускаем все запросы параллельно
        tasks = [fetch_tf_candles(tf) for tf in timeframes]
        results = await asyncio.gather(*tasks)
        
        # Обрабатываем результаты
        for tf, candles in results:
            if not candles or len(candles) < 50:
                continue
            
            # Кэшируем свечи для последующего использования
            candles_cache[tf] = candles
            
            try:
                # Используем MTF builder с пониженными требованиями (50 свечей)
                features = self.features_mtf.build(
                    symbol=symbol,
                    timeframe=tf,
                    candles=candles,
                    open_interest=None,
                    funding=None,
                    long_short=None,
                )
                
                if features:
                    trends[tf] = features.trend_bias
                    adx_values[tf] = features.adx
                    rsi_values[tf] = features.rsi
                    ema_positions[tf] = features.ema_position
                    volume_spikes[tf] = features.volume_spike
                    atr_values[tf] = features.atr
                    
            except Exception as e:
                logging.debug(f"SignalEngine: {symbol} - {tf} analysis failed: {e}")
                continue
        
        if not trends:
            return None
        
        # Создаем объект анализа и сохраняем кэш свечей
        mtf = MultiTimeframeAnalysis(
            trends=trends,
            adx_values=adx_values,
            rsi_values=rsi_values,
            ema_positions=ema_positions,
            volume_spikes=volume_spikes,
            atr_values=atr_values,
        )
        
        # Сохраняем кэш в объекте для последующего использования
        mtf.candles_cache = candles_cache  # type: ignore
        
        return mtf

    async def _analyze_smart_money(self, symbol: str) -> Dict:
        """
        ПРОФЕССИОНАЛЬНЫЙ анализ смарт-мани: OI, funding, long/short ratio, OI history.
        
        ОПТИМИЗИРОВАНО: параллельная загрузка всех метрик.
        """
        smart_money = {
            "oi_delta": 0.0,
            "funding_rate": None,
            "funding_delta": None,
            "long_short_ratio": None,
            "oi_trend": "neutral",
            "oi_history": [],
            "oi_data": None,  # Кэшируем для переиспользования
            "funding_data": None,
            "ls_ratio_data": None,
        }
        
        # ПАРАЛЛЕЛЬНАЯ загрузка всех smart money метрик
        async def fetch_oi():
            try:
                return await self.bybit.fetch_open_interest(symbol, interval="5min", limit=50)
            except Exception:
                return None
        
        async def fetch_funding():
            try:
                # Берём историю, чтобы посчитать ΔFunding (последнее - предпоследнее).
                hist = await self.bybit.fetch_funding_history(symbol, limit=10)
                if hist and len(hist) >= 2:
                    return hist
                # Fallback на текущий (как раньше)
                return await self.bybit.fetch_funding_rate(symbol, limit=5)
            except Exception:
                return None
        
        async def fetch_ls_ratio():
            try:
                return await self.bybit.fetch_long_short_ratio(symbol, period="5min", limit=50)
            except Exception:
                return None
        
        # Запускаем все запросы параллельно
        oi_data, funding, ls_ratio = await asyncio.gather(
            fetch_oi(), fetch_funding(), fetch_ls_ratio()
        )
        
        # Обрабатываем Open Interest
        if oi_data and len(oi_data) >= 10:
            recent_oi = [x["value"] for x in oi_data[-10:]]
            smart_money["oi_history"] = recent_oi
            smart_money["oi_data"] = oi_data  # Кэшируем
            
            if len(recent_oi) >= 2:
                oi_delta = ((recent_oi[-1] - recent_oi[0]) / recent_oi[0]) * 100
                smart_money["oi_delta"] = oi_delta
                if oi_delta > 5:
                    smart_money["oi_trend"] = "increasing"
                elif oi_delta < -5:
                    smart_money["oi_trend"] = "decreasing"
        
        # Обрабатываем Funding rate
        if funding and len(funding) > 0:
            smart_money["funding_rate"] = float(funding[-1].get("rate", 0.0))
            smart_money["funding_data"] = funding  # Кэшируем
            if len(funding) >= 2:
                prev = float(funding[-2].get("rate", 0.0))
                smart_money["funding_delta"] = float(smart_money["funding_rate"]) - prev
        
        # Обрабатываем Long/Short ratio
        if ls_ratio and len(ls_ratio) > 0:
            smart_money["long_short_ratio"] = float(ls_ratio[-1].get("long_short_ratio", 1.0))
            smart_money["ls_ratio_data"] = ls_ratio  # Кэшируем
        
        return smart_money

    async def _analyze_order_flow(self, symbol: str) -> Optional[OrderFlowMetrics]:
        """
        ORDER FLOW АНАЛИЗ — реальный спрос и предложение.
        
        Это то, что РЕАЛЬНО двигает цену:
        - Market Delta (покупки - продажи)
        - Order Book Imbalance (дисбаланс в стакане)
        - Volume Anomalies (аномальные объёмы)
        - CVD (накопленная дельта)
        """
        try:
            analyzer = OrderFlowAnalyzer()
            try:
                metrics = await analyzer.analyze(symbol)
                
                if metrics:
                    # ═══════════════════════════════════════════════════════════
                    # ФИЛЬТР ЛИКВИДНОСТИ: проверяем глубину стакана в USD
                    # Минимум $50K суммарно в топ-50 уровнях bid+ask
                    # ═══════════════════════════════════════════════════════════
                    total_book_depth = metrics.bid_volume + metrics.ask_volume
                    
                    # Получаем примерную цену для расчёта в USD
                    # Для BTC: 1 контракт = 1 BTC = ~$90K
                    # Для ETH: 1 контракт = 1 ETH = ~$3K
                    # Берём приблизительную оценку через данные стакана
                    approx_price = 1.0  # Для безопасности
                    try:
                        # Пробуем получить цену из кэша или ticker
                        if "BTCUSDT" in symbol:
                            approx_price = 90000
                        elif "ETHUSDT" in symbol:
                            approx_price = 3000
                        elif "SOLUSDT" in symbol:
                            approx_price = 130
                        else:
                            # Для остальных используем среднюю цену $50
                            approx_price = 50
                    except:
                        approx_price = 50
                    
                    book_depth_usd = total_book_depth * approx_price
                    min_book_depth_usd = 50_000  # $50K минимум
                    
                    if book_depth_usd < min_book_depth_usd:
                        logging.info(
                            f"📉 {symbol}: тонкий стакан (${book_depth_usd/1000:.0f}K < ${min_book_depth_usd/1000:.0f}K), "
                            f"bid={metrics.bid_volume:.0f}, ask={metrics.ask_volume:.0f}"
                        )
                        metrics.is_low_liquidity = True
                    else:
                        metrics.is_low_liquidity = False
                    
                    # Логируем значимые дисбалансы
                    if abs(metrics.imbalance_score) > 20:
                        logging.info(
                            f"📊 ORDER FLOW {symbol}: "
                            f"score={metrics.imbalance_score:+.1f} ({metrics.signal}) | "
                            f"delta_5m={metrics.delta_5m:+.2f} | "
                            f"book={metrics.book_imbalance:+.2%} | "
                            f"depth={total_book_depth:.0f}"
                        )
                    
                    if metrics.is_super_anomaly:
                        logging.warning(f"🔥 SUPER ANOMALY {symbol}: volume {metrics.volume_ratio:.1f}x normal!")
                    elif metrics.is_anomaly:
                        logging.info(f"⚡ ANOMALY {symbol}: volume {metrics.volume_ratio:.1f}x normal")
                
                return metrics
            finally:
                await analyzer.close()
        except Exception as e:
            logging.debug(f"OrderFlow analysis failed for {symbol}: {e}")
            return None

    async def _get_features_for_timeframe(
        self, 
        symbol: str, 
        timeframe: str,
        candles_cache: Optional[Dict[str, List]] = None,
        smart_money_cache: Optional[Dict] = None,
    ) -> Optional[FeatureBundle]:
        """
        Получает features для конкретного таймфрейма с производными данными.
        
        ОПТИМИЗИРОВАНО: использует кэшированные данные если доступны.
        
        Args:
            symbol: Торговый символ
            timeframe: Таймфрейм
            candles_cache: Кэш свечей от _analyze_multitimeframes
            smart_money_cache: Кэш smart money данных от _analyze_smart_money
        """
        try:
            # Используем кэшированные свечи если есть
            if candles_cache and timeframe in candles_cache:
                candles = candles_cache[timeframe]
            else:
                candles = await self.bybit.fetch_ohlcv(symbol, interval=timeframe, limit=400)
            
            if not candles or len(candles) < 50:
                return None
            
            # Используем кэшированные smart money данные если есть
            if smart_money_cache:
                oi = smart_money_cache.get("oi_data")
                funding = smart_money_cache.get("funding_data")
                long_short = smart_money_cache.get("ls_ratio_data")
            else:
                # Загружаем параллельно если кэша нет
                async def fetch_oi():
                    try:
                        return await self.bybit.fetch_open_interest(symbol, interval="5min", limit=50)
                    except Exception:
                        return None
                
                async def fetch_funding():
                    try:
                        return await self.bybit.fetch_funding_rate(symbol, limit=5)
                    except Exception:
                        return None
                
                async def fetch_ls():
                    try:
                        return await self.bybit.fetch_long_short_ratio(symbol, period="5min", limit=50)
                    except Exception:
                        return None
                
                oi, funding, long_short = await asyncio.gather(
                    fetch_oi(), fetch_funding(), fetch_ls()
                )
            
            return self.features.build(
                symbol=symbol,
                timeframe=timeframe,
                candles=candles,
                open_interest=oi,
                funding=funding,
                long_short=long_short,
            )
        except Exception:
            return None

    def _build_signal_deep(
        self,
        symbol: str,
        features: FeatureBundle,
        mtf_analysis: MultiTimeframeAnalysis,
        smart_money: Dict,
        relaxed: bool = False,
        news_data: Optional[Tuple[float, Optional[str], Optional[NewsPulse]]] = None,
        order_blocks: Optional[OrderBlockAnalysis] = None,
        session_info: Optional[SessionInfo] = None,
        liq_analysis: Optional[LiquidationAnalysis] = None,
        reject_map: Optional[Dict[str, str]] = None,
    ) -> Optional[TradingSignal]:
        """
        Строит сигнал на основе глубокого анализа.
        
        ПРОФЕССИОНАЛЬНЫЙ АНАЛИЗ включает:
        - Order Blocks для точных уровней TP/SL
        - Session Analysis для контекста времени
        - Liquidation Levels как магниты для цены
        
        Args:
            news_data: Tuple (news_score, news_note, best_pulse) 
            order_blocks: Анализ институциональных зон
            session_info: Информация о текущей сессии
            liq_analysis: Уровни ликвидаций
        """
        # Распаковываем новостные данные
        news_score = 0.0
        news_note = None
        news_pulse = None
        if news_data:
            news_score, news_note, news_pulse = news_data
        
        # Определяем направление на основе мультитаймфрейм анализа
        direction = self._determine_direction_deep(features, mtf_analysis, relaxed)
        
        if direction is None:
            logging.info(f"SignalEngine: {symbol} ❌ не удалось определить направление")
            if reject_map is not None:
                reject_map[symbol] = "no_direction"
            return None
        
        entry = float(features.df["close"].iloc[-1])
        atr = features.atr

        # Trade parameters (enforced)
        leverage_eff = int(self.config.leverage)
        position_pct_eff = float(self.config.position_pct)
        if features.raw:
            leverage_eff = int(features.raw.get("leverage_eff") or leverage_eff)
            position_pct_eff = float(features.raw.get("position_pct_eff") or position_pct_eff)
        leverage_eff = max(20, min(50, leverage_eff))
        position_pct_eff = max(10.0, min(20.0, position_pct_eff))
        
        # Проверка волатильности (смягчено для будних дней с низкой волатильностью)
        atr_pct = (atr / entry) * 100
        min_atr = 0.2 if relaxed else 0.35  # Было 0.3/0.5
        if atr_pct < min_atr:
            logging.info(f"SignalEngine: {symbol} ❌ низкая волатильность (ATR={atr_pct:.2f}%)")
            if reject_map is not None:
                reject_map[symbol] = "low_atr"
            return None
        
        # Расчет реального потенциала движения на основе уровней и ATR
        # ПРОФЕССИОНАЛЬНЫЙ расчет реального потенциала движения
        # Теперь включает: Volume Profile, психологические уровни, ликвидации, swing points, фибоначчи
        potential_tp_pct = self._calculate_potential_movement(
            features.df, 
            direction, 
            entry, 
            atr,
            mtf_analysis,
            features  # Передаем features для доступа к ликвидациям
        )
        
        # ═══════════════════════════════════════════════════════════
        # РАСЧЁТ ДВУХ УРОВНЕЙ TP — ПРИВЯЗКА К УРОВНЯМ
        # TP1 - ближний, привязан к ближайшему уровню (до 100% профита)
        # TP2 - дальний (максимальный потенциал до 250%)
        # ═══════════════════════════════════════════════════════════
        
        # TP1 жёстко по правилам: 60–100% профита (масштабируем от реального плеча)
        hard_min_tp_pct = max(0.6, float(self.config.thresholds.min_tp_pct))  # минимум 60%
        hard_max_tp_pct = 1.0  # максимум 100%
        min_tp_price_delta = hard_min_tp_pct / leverage_eff
        max_tp1_price_delta = hard_max_tp_pct / leverage_eff

        # TP2 feature flag (можно временно выключить)
        tp2_enabled = bool(getattr(self.config, "features", None) and getattr(self.config.features, "tp2_enabled", True))

        # TP2 (если включён): до 250% профита, масштабируем от плеча
        max_tp2_price_delta = 2.5 / leverage_eff
        
        # ═══════════════════════════════════════════════════════════
        # TP1 — ПРОСТОЙ РАСЧЁТ НА ОСНОВЕ ATR
        # ATR показывает реальную волатильность, используем его!
        # ═══════════════════════════════════════════════════════════
        
        # Базовый TP1 = 1.5-2.0 ATR (зависит от силы тренда)
        adx_avg = sum(mtf_analysis.adx_values.values()) / max(1, len(mtf_analysis.adx_values))
        
        # Сильный тренд (ADX > 30) → можно брать больше
        # Слабый тренд (ADX < 20) → берём меньше
        if adx_avg > 30:
            atr_multiplier = 2.0
        elif adx_avg > 20:
            atr_multiplier = 1.7
        else:
            atr_multiplier = 1.5
        
        atr_tp1 = (atr * atr_multiplier) / entry

        # ──────────────────────────────────────────────────────────
        # TP1 как "реальная цель":
        # - базируемся на доле оценённого потенциала (potential_tp_pct)
        # - привязываем к ближайшим уровням (psych / volume profile) если они попадают в коридор 60–100%
        # - сохраняем жёсткие рамки по профиту (60–100%)
        # ──────────────────────────────────────────────────────────
        # Доля потенциала на TP1: 25–40% (сильный тренд → выше доля).
        pot_share = 0.40 if adx_avg > 30 else 0.32 if adx_avg > 22 else 0.25
        tp1_from_potential = potential_tp_pct * pot_share

        # Кандидат 1: ATR-база
        tp1_candidates = [atr_tp1, tp1_from_potential]

        # Кандидат 2: уровни (psych + volume profile)
        try:
            if features.raw:
                psych = features.raw.get("psych_levels") or {}
                vp = features.raw.get("volume_profile") or {}
                if getattr(self.config, "features", None) and self.config.features.use_vwap:
                    vwap_levels = features.raw.get("vwap_levels") or {}
                else:
                    vwap_levels = {}
                if "Long" in direction:
                    for level in [
                        psych.get("nearest_above"),
                        vp.get("va_high"),
                        vp.get("poc"),
                        vwap_levels.get("vwap"),
                        vwap_levels.get("anchored_from_swing_low"),
                        vwap_levels.get("anchored_from_swing_high"),
                    ]:
                        if level:
                            delta = (float(level) - entry) / entry
                            tp1_candidates.append(delta)
                else:
                    for level in [
                        psych.get("nearest_below"),
                        vp.get("va_low"),
                        vp.get("poc"),
                        vwap_levels.get("vwap"),
                        vwap_levels.get("anchored_from_swing_low"),
                        vwap_levels.get("anchored_from_swing_high"),
                    ]:
                        if level:
                            delta = (entry - float(level)) / entry
                            tp1_candidates.append(delta)
        except Exception:
            pass

        # Выбираем "самую близкую реальную цель" в коридоре.
        # Приоритет: уровни/потенциал/ATR, но финально выбираем минимальный delta,
        # который не ниже минимума и не выше максимума.
        tp1_price_delta = None
        for d in sorted(tp1_candidates):
            if d is None:
                continue
            if min_tp_price_delta <= d <= max_tp1_price_delta:
                tp1_price_delta = float(d)
                break

        # Если ничего не попало в диапазон — fallback на ATR, затем clamp.
        if tp1_price_delta is None:
            tp1_price_delta = max(min_tp_price_delta, min(atr_tp1, max_tp1_price_delta))
        
        # Если есть близкий уровень (ближе чем текущий TP1) — используем его (как refinement)
        level_delta = None
        level_source = None
        
        if features.raw and "psych_levels" in features.raw:
            psych = features.raw["psych_levels"]
            if "Long" in direction and psych.get("nearest_above"):
                delta = (psych["nearest_above"] - entry) / entry
                if min_tp_price_delta <= delta < tp1_price_delta:
                    level_delta = delta * 0.98
                    level_source = "PSYCH"
            elif "Short" in direction and psych.get("nearest_below"):
                delta = (entry - psych["nearest_below"]) / entry
                if min_tp_price_delta <= delta < tp1_price_delta:
                    level_delta = delta * 0.98
                    level_source = "PSYCH"
        
        # Используем уровень если он ближе текущего TP1 и в коридоре
        if level_delta and min_tp_price_delta <= level_delta <= max_tp1_price_delta and level_delta < tp1_price_delta:
            tp1_price_delta = level_delta
            tp1_source = level_source
        else:
            tp1_source = "LEVEL/POT/ATR"
        
        # Логируем
        profit_pct = tp1_price_delta * leverage_eff * 100
        logging.info(f"🎯 TP1: {tp1_source} = {tp1_price_delta*100:.2f}% цены ({profit_pct:.0f}% профит) [ATR mult={atr_multiplier:.1f}]")
        
        # ═══════════════════════════════════════════════════════════
        # РАСЧЁТ TP2 — дальний, на основе потенциала
        # ═══════════════════════════════════════════════════════════
        # Минимум в 1.5 раза дальше TP1, максимум 80% потенциала
        tp2_from_potential = min(potential_tp_pct * 0.8, max_tp2_price_delta)
        tp2_min_distance = tp1_price_delta * 1.5
        
        tp2_price_delta = max(tp2_from_potential, tp2_min_distance)
        tp2_price_delta = min(tp2_price_delta, max_tp2_price_delta)  # Жёсткий лимит
        
        # ═══════════════════════════════════════════════════════════
        # SL - ПРОФЕССИОНАЛЬНЫЙ РАСЧЕТ
        # ═══════════════════════════════════════════════════════════
        # Минимум 2.0 ATR чтобы не выбивало шумом (было 1.2!)
        # Учитываем волатильность: чем выше ATR%, тем дальше стоп
        # ═══════════════════════════════════════════════════════════
        
        atr_pct = (atr / entry) * 100  # ATR в процентах от цены
        
        # Динамический множитель ATR для стопа:
        # - Низкая волатильность (ATR < 1%): 2.5 ATR
        # - Средняя волатильность (1-2%): 2.0 ATR  
        # - Высокая волатильность (>2%): 1.8 ATR
        if atr_pct < 1.0:
            sl_atr_multiplier = 2.5
        elif atr_pct < 2.0:
            sl_atr_multiplier = 2.0
        else:
            sl_atr_multiplier = 1.8
        
        sl_atr = (atr * sl_atr_multiplier) / entry
        
        # Минимальный стоп 0.6% от цены (30% депозита с 50x) — даём цене дышать!
        # Максимальный стоп 1.2% от цены (60% депозита с 50x) — лучший R:R
        # При TP1 2% → R:R = 2/0.8 = 2.5 ✓
        min_sl_pct = 0.006  # 0.6% от цены — не выбьет шумом
        max_sl_pct = 0.012  # 1.2% от цены
        
        price_sl_delta = max(min_sl_pct, min(max_sl_pct, sl_atr))
        
        # ═══════════════════════════════════════════════════════════
        # ORDER BLOCKS — корректировка SL за ближайший блок
        # ═══════════════════════════════════════════════════════════
        ob_sl_adjustment = None
        ob_tp_target = None
        
        if order_blocks:
            if "Long" in direction:
                # Для лонга: SL за бычий OB (поддержка), TP на медвежий OB (сопротивление)
                if order_blocks.nearest_bullish:
                    ob_sl_price = order_blocks.nearest_bullish.low * 0.998  # Чуть ниже OB
                    ob_sl_delta = (entry - ob_sl_price) / entry
                    # Разрешаем OB SL только если он улучшает R:R
                    if ob_sl_delta <= max_sl_pct and ob_sl_delta >= min_sl_pct and ob_sl_delta < price_sl_delta:
                        price_sl_delta = ob_sl_delta
                        ob_sl_adjustment = order_blocks.nearest_bullish
                        logging.debug(f"📦 {symbol} SL adjusted to bullish OB: {ob_sl_price:.4f}")
                
                if order_blocks.nearest_bearish:
                    ob_tp_price = order_blocks.nearest_bearish.low  # Нижняя граница медвежьего OB
                    ob_tp_delta = (ob_tp_price - entry) / entry
                    if ob_tp_delta > tp1_price_delta:
                        tp2_price_delta = max(tp2_price_delta, min(ob_tp_delta * 0.95, max_tp2_price_delta))  # 95% до OB, но с лимитом
                        ob_tp_target = order_blocks.nearest_bearish
            else:  # Short
                # Для шорта: SL за медвежий OB, TP на бычий OB
                if order_blocks.nearest_bearish:
                    ob_sl_price = order_blocks.nearest_bearish.high * 1.002
                    ob_sl_delta = (ob_sl_price - entry) / entry
                    # Разрешаем OB SL только если он улучшает R:R
                    if ob_sl_delta <= max_sl_pct and ob_sl_delta >= min_sl_pct and ob_sl_delta < price_sl_delta:
                        price_sl_delta = ob_sl_delta
                        ob_sl_adjustment = order_blocks.nearest_bearish
                
                if order_blocks.nearest_bullish:
                    ob_tp_price = order_blocks.nearest_bullish.high
                    ob_tp_delta = (entry - ob_tp_price) / entry
                    if ob_tp_delta > tp1_price_delta:
                        tp2_price_delta = max(tp2_price_delta, min(ob_tp_delta * 0.95, max_tp2_price_delta))  # С лимитом
                        ob_tp_target = order_blocks.nearest_bullish
        
        # ═══════════════════════════════════════════════════════════
        # LIQUIDATION LEVELS — магниты для TP
        # ═══════════════════════════════════════════════════════════
        liq_tp_target = None
        
        if liq_analysis:
            if "Long" in direction:
                # Для лонга: TP на уровне ликвидаций шортов (магнит вверх)
                if liq_analysis.nearest_short_liq:
                    liq_price = liq_analysis.nearest_short_liq.price
                    liq_tp_delta = (liq_price - entry) / entry
                    if liq_tp_delta > tp1_price_delta:
                        # Используем уровень ликвидаций как потенциальный TP2
                        if liq_tp_delta < tp2_price_delta * 1.5:  # Не слишком далеко
                            tp2_price_delta = max(tp2_price_delta, min(liq_tp_delta * 0.98, max_tp2_price_delta))  # С лимитом
                            liq_tp_target = liq_analysis.nearest_short_liq
                            logging.debug(f"💧 {symbol} TP2 adjusted to short liq level: {liq_price:.4f}")
            else:  # Short
                if liq_analysis.nearest_long_liq:
                    liq_price = liq_analysis.nearest_long_liq.price
                    liq_tp_delta = (entry - liq_price) / entry
                    if liq_tp_delta > tp1_price_delta:
                        if liq_tp_delta < tp2_price_delta * 1.5:
                            tp2_price_delta = max(tp2_price_delta, min(liq_tp_delta * 0.98, max_tp2_price_delta))
                            liq_tp_target = liq_analysis.nearest_long_liq
        
        # ═══════════════════════════════════════════════════════════
        # ФИНАЛЬНЫЕ ЛИМИТЫ — гарантируем что TP не вышли за пределы
        # ═══════════════════════════════════════════════════════════
        tp1_price_delta = min(tp1_price_delta, max_tp1_price_delta)
        tp2_price_delta = min(tp2_price_delta, max_tp2_price_delta)

        # Если TP1 слишком маленький относительно SL, пытаемся дотянуть его (но не выше max_tp1).
        # Это снижает количество отбраковок по R:R, но не ломает лимит 60–100%.
        target_rr_soft = max(1.3, min(self.config.thresholds.min_rr, 1.7))
        if price_sl_delta > 0 and (tp1_price_delta / price_sl_delta) < target_rr_soft:
            tp1_price_delta = min(max_tp1_price_delta, max(tp1_price_delta, price_sl_delta * target_rr_soft))
        
        # Профиты в %
        profit_pct_tp1 = tp1_price_delta * leverage_eff * 100
        profit_pct_tp2 = tp2_price_delta * leverage_eff * 100
        
        # ЛОГИРОВАНИЕ
        if tp2_enabled:
            logging.info(
                f"💰 {symbol} TP/SL расчет: "
                f"TP1={tp1_price_delta*100:.2f}% цены ({profit_pct_tp1:.0f}% профит), "
                f"TP2={tp2_price_delta*100:.2f}% цены ({profit_pct_tp2:.0f}% профит), "
                f"SL={price_sl_delta*100:.2f}% цены"
            )
        else:
            logging.info(
                f"💰 {symbol} TP/SL расчет: "
                f"TP1={tp1_price_delta*100:.2f}% цены ({profit_pct_tp1:.0f}% профит), "
                f"SL={price_sl_delta*100:.2f}% цены"
            )
        
        if "Long" in direction:
            take_profit = entry * (1 + tp1_price_delta)
            take_profit_2 = entry * (1 + tp2_price_delta)
            stop_loss = entry * (1 - price_sl_delta)
        else:
            take_profit = entry * (1 - tp1_price_delta)
            take_profit_2 = entry * (1 - tp2_price_delta)
            stop_loss = entry * (1 + price_sl_delta)
        
        # Проверка R:R (по TP1 - ближний)
        risk = abs(entry - stop_loss)
        reward = abs(take_profit - entry)
        risk_reward = reward / risk if risk > 0 else 0
        
        min_rr = 1.2 if relaxed else self.config.thresholds.min_rr
        if risk_reward < min_rr:
            logging.info(f"SignalEngine: {symbol} ❌ низкий R:R ({risk_reward:.2f} < {min_rr})")
            if reject_map is not None:
                reject_map[symbol] = "low_rr"
            return None
        
        # Формируем reasoning на основе глубокого анализа
        reasoning = []
        
        # Мультитаймфрейм подтверждения
        confirmations = []
        for tf, trend in mtf_analysis.trends.items():
            if trend == ("bullish" if "Long" in direction else "bearish"):
                confirmations.append(tf)
        if confirmations:
            reasoning.append(f"Подтверждение на {len(confirmations)} TF: {', '.join(confirmations)}")
        
        # Технические индикаторы
        adx_4h = mtf_analysis.adx_values.get('4h', 0)
        adx_4h_val = float(adx_4h) if not isinstance(adx_4h, (list, tuple)) else 0
        reasoning.append(f"ADX {features.adx:.1f} ({adx_4h_val:.1f} на 4H)")
        reasoning.append(f"RSI {features.rsi:.1f}")

        # Secondary modifiers (по фиче-флагу): MACD/BB как режим/коррекция confidence
        try:
            if getattr(self.config, "features", None) and self.config.features.use_macd_bb_modifiers and features.raw:
                mh = features.raw.get("macd_hist")
                bw = features.raw.get("bb_width_pct")
                bp = features.raw.get("bb_pos")
                parts = []
                if mh is not None:
                    parts.append(f"MACD hist {float(mh):+.4f}")
                if bw is not None:
                    parts.append(f"BB width {float(bw):.1f}%")
                if bp is not None:
                    parts.append(f"BB pos {float(bp):.2f}")
                if parts:
                    reasoning.append("📎 " + " | ".join(parts))
        except Exception:
            pass

        # VWAP / Anchored VWAP (contextual levels)
        try:
            if getattr(self.config, "features", None) and self.config.features.use_vwap and features.raw:
                vwap = features.raw.get("vwap")
                dist = features.raw.get("vwap_dist_pct")
                avl = features.raw.get("avwap_from_swing_low")
                avh = features.raw.get("avwap_from_swing_high")
                parts = []
                if vwap is not None and dist is not None:
                    parts.append(f"VWAP {float(vwap):.4f} ({float(dist):+.2f}%)")
                if avl is not None:
                    parts.append(f"aVWAP(low) {float(avl):.4f}")
                if avh is not None:
                    parts.append(f"aVWAP(high) {float(avh):.4f}")
                if parts:
                    reasoning.append("🧭 " + " | ".join(parts))
        except Exception:
            pass
        
        # Смарт-мани
        if smart_money["oi_trend"] != "neutral":
            reasoning.append(f"OI {smart_money['oi_trend']} ({smart_money['oi_delta']:+.1f}%)")
        if smart_money["funding_rate"] is not None:
            fr = smart_money["funding_rate"]
            reasoning.append(f"Funding {fr:+.4%}")
        if smart_money.get("funding_delta") is not None:
            fd = smart_money.get("funding_delta", 0.0)
            try:
                reasoning.append(f"ΔFunding {float(fd):+.4%}")
            except Exception:
                pass
        if smart_money["long_short_ratio"] is not None:
            ls = smart_money["long_short_ratio"]
            reasoning.append(f"LS ratio {ls:.2f}")
        
        # Объем
        if features.volume_spike:
            reasoning.append("Объём >2x сред.")
        
        # ORDER FLOW — главный индикатор!
        order_flow = features.raw.get("order_flow") if features.raw else None
        if order_flow and isinstance(order_flow, OrderFlowMetrics):
            if abs(order_flow.imbalance_score) > 20:
                reasoning.append(f"📊 Order Flow: {order_flow.signal} ({order_flow.imbalance_score:+.0f})")
            if order_flow.is_super_anomaly:
                reasoning.append(f"🔥 АНОМАЛИЯ: объём {order_flow.volume_ratio:.1f}x")
            elif order_flow.is_anomaly:
                reasoning.append(f"⚡ Объём {order_flow.volume_ratio:.1f}x от нормы")
            if order_flow.book_imbalance != 0:
                side = "покупатели" if order_flow.book_imbalance > 0 else "продавцы"
                reasoning.append(f"Стакан: {side} +{abs(order_flow.book_imbalance):.0%}")

        # Добавляем информацию о потенциале (показываем только TP1)
        reasoning.append(f"Потенциал TP1: +{profit_pct_tp1:.0f}%")
        
        # 📦 ORDER BLOCKS — институциональные уровни (показываем ВСЕГДА если найдены)
        if order_blocks:
            ob_info = []
            if order_blocks.nearest_bullish:
                ob = order_blocks.nearest_bullish
                dist_pct = abs(ob.high - entry) / entry * 100
                if ob_sl_adjustment and ob == ob_sl_adjustment:
                    ob_info.append(f"📦 Bullish OB: {ob.high:.4f} (SL) ↓{dist_pct:.1f}%")
                else:
                    ob_info.append(f"📦 Bullish OB: {ob.high:.4f} ↓{dist_pct:.1f}% (сила {ob.strength:.1f})")
            
            if order_blocks.nearest_bearish:
                ob = order_blocks.nearest_bearish
                dist_pct = abs(ob.low - entry) / entry * 100
                # TP2 скрываем из выдачи — показываем просто как ближайшее сопротивление/уровень
                ob_info.append(f"📦 Bearish OB: {ob.low:.4f} ↑{dist_pct:.1f}% (сила {ob.strength:.1f})")
            
            if ob_info:
                reasoning.extend(ob_info)
            else:
                # Показываем даже если нет ближайших, но есть блоки
                total_obs = len(order_blocks.bullish_blocks) + len(order_blocks.bearish_blocks)
                if total_obs > 0:
                    reasoning.append(f"📦 Order Blocks: найдено {total_obs} зон (далеко от цены)")
        
        # 💧 LIQUIDATION LEVELS — магниты для цены (в выдаче без упоминания TP2)
        if liq_tp_target:
            reasoning.append(f"💧 Уровень ликвидаций рядом ({liq_tp_target.type})")
        if liq_analysis and liq_analysis.bias != "neutral":
            bias_text = "охота на лонги" if liq_analysis.bias == "hunt_longs" else "охота на шорты"
            if (liq_analysis.bias == "hunt_longs" and "Short" in direction) or \
               (liq_analysis.bias == "hunt_shorts" and "Long" in direction):
                reasoning.append(f"💧 Liquidation bias: {bias_text} ✅")
            else:
                reasoning.insert(0, f"⚠️ Liquidation bias: {bias_text} — против нас!")
        
        # ⏰ SESSION ANALYSIS — время торговли
        if session_info:
            if session_info.volatility_expected == "extreme":
                reasoning.append(f"🔥 {session_info.current_session.upper()}: экстремальная волатильность")
            elif session_info.volatility_expected == "high":
                reasoning.append(f"⚡ {session_info.current_session}: высокая волатильность")
            
            if session_info.recommended_action == "avoid":
                reasoning.insert(0, f"⚠️ Не рекомендуется торговать: {session_info.notes[0] if session_info.notes else 'плохая сессия'}")
            elif session_info.recommended_action == "caution":
                if session_info.notes:
                    reasoning.append(f"⚠️ {session_info.notes[0]}")

        # 🔥 WS ликвидации (Bybit) — только regime/risk контекст (единый формат 1m/5m/15m)
        if getattr(self.config, "features", None) and self.config.features.use_liquidations_ws:
            try:
                liq_ws = features.raw.get("liq_ws") if features.raw else None
                if liq_ws and isinstance(liq_ws, dict) and liq_ws.get("15m"):
                    agg = liq_ws["15m"]
                    total = float(agg.get("total_notional", 0.0))
                    count = int(agg.get("count", 0))
                    imb = float(agg.get("imbalance", 0.0))
                    if total > 0:
                        direction_ctx = "shorts liquidated" if imb > 0.15 else "longs liquidated" if imb < -0.15 else "mixed"
                        reasoning.append(f"🔥 Liq WS 15m: ${total/1e6:.1f}M ({count} tx) | {direction_ctx}")
            except Exception:
                pass
        
        # 📰 НОВОСТИ — влияют на sentiment и confidence!
        # Показываем новостной фон ВСЕГДА
        if news_pulse:
            sentiment_icon = "📈" if news_pulse.sentiment == "bullish" else "📉" if news_pulse.sentiment == "bearish" else "📊"
            category_text = f"[{news_pulse.category.upper()}]" if news_pulse.category != "general" else ""
            reasoning.append(f"{sentiment_icon} {category_text} {news_pulse.source}: {news_pulse.text[:55]}...")
            
            # Предупреждение если новости против направления
            if news_pulse.sentiment == "bearish" and "Long" in direction:
                reasoning.insert(0, "⚠️ Негативный новостной фон!")
            elif news_pulse.sentiment == "bullish" and "Short" in direction:
                reasoning.insert(0, "⚠️ Позитивный фон, но технически шорт!")
        elif news_note:
            reasoning.append(f"📰 {news_note}")
        else:
            # Показываем что новостей проверены, но ничего значимого
            reasoning.append("📰 Новостной фон: нейтральный")

        # 🧭 Fear & Greed — market regime (не сигнал входа)
        try:
            fng = features.raw.get("fear_greed") if features.raw else None
            if fng:
                value = int(getattr(fng, "value", fng.get("value")))  # type: ignore[union-attr]
                cls = str(getattr(fng, "classification", fng.get("classification", "")))  # type: ignore[union-attr]
                if 0 <= value <= 100:
                    reasoning.append(f"🧭 Fear&Greed: {value} ({cls})")
        except Exception:
            pass
        
        if tp2_enabled:
            logging.info(
                f"SignalEngine: {symbol} ✅ SIGNAL BUILT - {direction} | entry={entry:.4f} | RR={risk_reward:.2f} | "
                f"TP1={profit_pct_tp1:.0f}% | TP2={profit_pct_tp2:.0f}%"
            )
        else:
            logging.info(
                f"SignalEngine: {symbol} ✅ SIGNAL BUILT - {direction} | entry={entry:.4f} | RR={risk_reward:.2f} | "
                f"TP1={profit_pct_tp1:.0f}%"
            )
        # TP2 feature flag: если выключено — дублируем TP1
        if not tp2_enabled:
            take_profit_2 = take_profit

        # Собираем расширенный raw-контекст для self-analysis/journal.
        # Важно: сюда могут попадать dataclass/объекты (NewsPulse, SessionInfo, OrderFlowMetrics),
        # но журнал сам выбирает только нужные поля, так что сериализация здесь не требуется.
        raw_ctx: Dict = {}
        try:
            if isinstance(features.raw, dict):
                raw_ctx.update(features.raw)
        except Exception:
            raw_ctx = {}
        raw_ctx["mtf_analysis"] = mtf_analysis
        raw_ctx["smart_money"] = smart_money

        return TradingSignal(
            symbol=symbol,
            direction=direction,
            order_type="Market",
            mode="Cross margin",
            leverage=leverage_eff,
            deposit_usdt=self.config.base_deposit_usdt,
            position_pct=position_pct_eff,
            entry_price=entry,
            take_profit=take_profit,      # TP1 - ближний
            take_profit_2=take_profit_2,  # TP2 - дальний
            stop_loss=stop_loss,
            confidence=0.0,  # заполнится позже
            reasoning=reasoning,
            timeframe=features.timeframe,
            raw=raw_ctx,
        )

    def _determine_direction_deep(
        self,
        features: FeatureBundle,
        mtf_analysis: MultiTimeframeAnalysis,
        relaxed: bool = False
    ) -> Optional[str]:
        """
        Определяет направление на основе ТЕКУЩЕГО движения цены.
        
        ГЛАВНОЕ ПРАВИЛО: Следуем за ЦЕНОЙ, не за отстающими индикаторами!
        - MA/тренды отстают от цены
        - Смотрим на реальное движение последних свечей
        - Не шортим если цена растёт, не лонгуем если падает
        """
        df = features.df
        if df is None or len(df) < 20:
            return None
        
        # ═══════════════════════════════════════════════════════════
        # ШАГ 1: АНАЛИЗ ТЕКУЩЕГО ЦЕНОВОГО ДЕЙСТВИЯ
        # ═══════════════════════════════════════════════════════════
        current_price = df["close"].iloc[-1]
        
        # Изменение цены за последние N свечей
        price_5_bars_ago = df["close"].iloc[-6] if len(df) >= 6 else df["close"].iloc[0]
        price_10_bars_ago = df["close"].iloc[-11] if len(df) >= 11 else df["close"].iloc[0]
        price_20_bars_ago = df["close"].iloc[-21] if len(df) >= 21 else df["close"].iloc[0]
        
        pct_change_5 = (current_price - price_5_bars_ago) / price_5_bars_ago * 100
        pct_change_10 = (current_price - price_10_bars_ago) / price_10_bars_ago * 100
        pct_change_20 = (current_price - price_20_bars_ago) / price_20_bars_ago * 100
        
        # Подсчёт бычьих/медвежьих свечей за последние 10
        last_10_candles = df.tail(10)
        bullish_candles = sum(1 for _, c in last_10_candles.iterrows() if c["close"] > c["open"])
        bearish_candles = 10 - bullish_candles
        
        # ═══════════════════════════════════════════════════════════
        # ШАГ 2: ОПРЕДЕЛЯЕМ МОМЕНТУМ
        # ═══════════════════════════════════════════════════════════
        
        # Сильный восходящий моментум
        strong_up_momentum = (
            pct_change_5 > 1.0 or  # >1% за 5 свечей
            pct_change_10 > 2.0 or  # >2% за 10 свечей
            bullish_candles >= 7  # 7+ бычьих из 10
        )
        
        # Сильный нисходящий моментум
        strong_down_momentum = (
            pct_change_5 < -1.0 or
            pct_change_10 < -2.0 or
            bearish_candles >= 7
        )
        
        # ═══════════════════════════════════════════════════════════
        # ШАГ 3: АНАЛИЗ ТРЕНДОВ (как дополнение)
        # ═══════════════════════════════════════════════════════════
        tf_4h_trend = mtf_analysis.trends.get("4h", "range")
        tf_1d_trend = mtf_analysis.trends.get("1d", "range")
        tf_1h_trend = mtf_analysis.trends.get("1h", "range")
        tf_15m_trend = mtf_analysis.trends.get("15m", "range")
        
        bullish_count = sum(1 for t in [tf_15m_trend, tf_1h_trend, tf_4h_trend, tf_1d_trend] if t == "bullish")
        bearish_count = sum(1 for t in [tf_15m_trend, tf_1h_trend, tf_4h_trend, tf_1d_trend] if t == "bearish")
        # Противоречия между TF (грубая оценка): сколько TF "не согласны" друг с другом.
        contradictions = min(bullish_count, bearish_count)
        
        # ═══════════════════════════════════════════════════════════
        # ШАГ 4: ПРИНЯТИЕ РЕШЕНИЯ НА ОСНОВЕ МОМЕНТУМА
        # ═══════════════════════════════════════════════════════════
        
        # ЦЕНА РАСТЁТ → ТОЛЬКО ЛОНГ (неважно что показывают MA!)
        if strong_up_momentum:
            logging.info(
                f"🚀 РОСТ ЦЕНЫ: +{pct_change_5:.1f}% за 5 свечей, +{pct_change_10:.1f}% за 10, "
                f"бычьих свечей={bullish_candles}/10 → LONG"
            )
            return "Long Buy"
        
        # ЦЕНА ПАДАЕТ → ТОЛЬКО ШОРТ
        if strong_down_momentum:
            logging.info(
                f"📉 ПАДЕНИЕ ЦЕНЫ: {pct_change_5:.1f}% за 5 свечей, {pct_change_10:.1f}% за 10, "
                f"медвежьих свечей={bearish_candles}/10 → SHORT"
            )
            return "Short Sell"
        
        # ═══════════════════════════════════════════════════════════
        # ШАГ 5: НЕТ СИЛЬНОГО МОМЕНТУМА — используем тренды
        # ═══════════════════════════════════════════════════════════
        
        # Умеренный рост + бычьи TF
        if pct_change_10 > 0.5 and bullish_count >= 2:
            logging.info(f"📈 Умеренный рост: +{pct_change_10:.1f}%, bull TF={bullish_count}/4 → LONG")
            return "Long Buy"
        
        # Умеренное падение + медвежьи TF
        if pct_change_10 < -0.5 and bearish_count >= 2:
            logging.info(f"📉 Умеренное падение: {pct_change_10:.1f}%, bear TF={bearish_count}/4 → SHORT")
            return "Short Sell"

        # ──────────────────────────────────────────────────────────
        # Fallback для "крупняка" и спокойного рынка:
        # если нет сильного моментума и TF не дают консенсуса, используем EMA/ADX/RSI,
        # чтобы снизить отбраковки по причине "нет направления" (особенно для BTC/ETH).
        # ──────────────────────────────────────────────────────────
        try:
            sym = getattr(features, "symbol", "")
            is_major = sym in {"BTCUSDT", "ETHUSDT"}
            adx_now = float(features.adx)
            rsi_now = float(features.rsi)
            ema_pos = getattr(features, "ema_position", "mixed")
            trend_bias = getattr(features, "trend_bias", "range")

            # Не используем fallback если есть явные противоречия на TF (2+).
            if contradictions >= 2:
                return None

            # Для мажоров чуть мягче (они часто "range" по EMA, но всё равно ходят).
            if is_major:
                if (pct_change_20 > 0.3 or pct_change_10 > 0.2) and (adx_now >= 18) and (rsi_now >= 45):
                    return "Long Buy"
                if (pct_change_20 < -0.3 or pct_change_10 < -0.2) and (adx_now >= 18) and (rsi_now <= 55):
                    return "Short Sell"

            # Общий fallback (аккуратный): тренд/EMA и RSI не в экстремумах.
            if trend_bias == "bullish" and ema_pos in ("bullish", "mixed") and adx_now >= 20 and rsi_now < 72:
                return "Long Buy"
            if trend_bias == "bearish" and ema_pos in ("bearish", "mixed") and adx_now >= 20 and rsi_now > 28:
                return "Short Sell"
        except Exception:
            pass
        
        # Relaxed режим
        if relaxed:
            if pct_change_10 > 0:
                return "Long Buy"
            elif pct_change_10 < 0:
                return "Short Sell"
        
        logging.info(
            f"❌ Нет чёткого направления: chg5={pct_change_5:.1f}%, chg10={pct_change_10:.1f}%, "
            f"bull_candles={bullish_candles}, bull_tf={bullish_count}"
        )
        return None

    def _score_signal_deep(
        self,
        features: FeatureBundle,
        signal: TradingSignal,
        mtf_analysis: MultiTimeframeAnalysis,
        smart_money: Dict,
        news_score: float,
        coinalyze_metrics: Optional[dict],
    ) -> float:
        """
        ПЕРЕКАЛИБРОВАННАЯ система scoring.
        
        Максимальный теоретический score ~100 (не 200+!)
        
        Компоненты:
        - MTF согласованность: 0-15 (штраф если < 3 TF)
        - Сила трендов (ADX): 0-10
        - RSI позиционирование: 0-8
        - Smart Money: -10 to +15
        - Объём: 0-5
        - Новости: -5 to +10
        - Coinalyze: 0-5
        - Order Flow: -8 to +12
        - Order Blocks: 0-8
        - Liquidation Bias: -5 to +8
        - Session: -8 to +5
        - R:R бонус: 0-8
        
        Итого: ~100 максимум при идеальных условиях
        """
        score = 0.0
        penalties = 0.0  # Отдельно считаем штрафы для логирования
        
        # 1. Мультитаймфрейм согласованность (0-15 баллов, ШТРАФ если мало подтверждений)
        direction_target = "bullish" if "Long" in signal.direction else "bearish"
        confirmations = sum(1 for t in mtf_analysis.trends.values() if t == direction_target)
        contradictions = sum(1 for t in mtf_analysis.trends.values() if t != direction_target and t != "range")
        total_tfs = len(mtf_analysis.trends)
        
        if total_tfs > 0:
            consensus = confirmations / total_tfs
            score += consensus * 15  # Было 25
            
            # ШТРАФ за противоречия (новое!)
            if contradictions >= 2:
                penalties += 10
                score -= 10
            elif contradictions == 1:
                penalties += 5
                score -= 5
        
        # 2. Сила трендов (0-10 баллов, было 20)
        avg_adx = sum(mtf_analysis.adx_values.values()) / len(mtf_analysis.adx_values) if mtf_analysis.adx_values else 0
        if avg_adx >= 30:
            score += 10
        elif avg_adx >= 25:
            score += 8
        elif avg_adx >= 20:
            score += 5
        elif avg_adx < 15:
            # Слабый тренд — штраф
            penalties += 5
            score -= 5
        
        # 3. RSI позиционирование (0-8 баллов, было 15)
        primary_rsi = features.rsi
        if "Long" in signal.direction:
            if 30 <= primary_rsi <= 45:
                score += 8  # Идеальная зона
            elif 25 <= primary_rsi < 30 or 45 < primary_rsi <= 55:
                score += 5
            elif primary_rsi > 70:
                # Перекупленность для лонга — штраф
                penalties += 5
                score -= 5
        else:  # Short
            if 55 <= primary_rsi <= 70:
                score += 8  # Идеальная зона
            elif 50 <= primary_rsi < 55 or 70 < primary_rsi <= 75:
                score += 5
            elif primary_rsi < 30:
                # Перепроданность для шорта — штраф
                penalties += 5
                score -= 5

        # 3b. MACD / Bollinger modifiers (secondary; НЕ меняют направление)
        try:
            if getattr(self.config, "features", None) and self.config.features.use_macd_bb_modifiers:
                raw = features.raw or {}
                macd_hist = raw.get("macd_hist")
                bb_width_pct = raw.get("bb_width_pct")
                bb_pos = raw.get("bb_pos")

                # MACD: против направления → небольшой штраф; по направлению → небольшой бонус
                if macd_hist is not None:
                    mh = float(macd_hist)
                    if "Long" in signal.direction:
                        if mh < 0:
                            penalties += 2
                            score -= 2
                        elif mh > 0:
                            score += 1.5
                    else:
                        if mh > 0:
                            penalties += 2
                            score -= 2
                        elif mh < 0:
                            score += 1.5

                # Bollinger: режим волатильности/растяжения
                if bb_width_pct is not None:
                    w = float(bb_width_pct)
                    # очень высокая волатильность = риск
                    if w >= 10.0:
                        penalties += 3
                        score -= 3
                    elif w >= 6.0:
                        penalties += 2
                        score -= 2
                    # очень узкие полосы = "squeeze" → тоже риск (может резко выбить)
                    elif w <= 1.0:
                        penalties += 1
                        score -= 1

                # BB position: если цена в экстремуме против направления — риск
                if bb_pos is not None:
                    p = float(bb_pos)  # 0..1
                    if "Long" in signal.direction and p > 0.95:
                        penalties += 2
                        score -= 2
                    elif "Short" in signal.direction and p < 0.05:
                        penalties += 2
                        score -= 2
        except Exception:
            pass

        # 3c. VWAP / Anchored VWAP (contextual levels; НЕ фильтр входа)
        try:
            if getattr(self.config, "features", None) and self.config.features.use_vwap:
                raw = features.raw or {}
                vwap = raw.get("vwap")
                vwap_dist_pct = raw.get("vwap_dist_pct")
                if vwap is not None and vwap_dist_pct is not None:
                    dist = float(vwap_dist_pct)  # close-vwap in % of close
                    if "Long" in signal.direction:
                        if dist >= 0:
                            score += 1  # цена выше VWAP = поддержка лонга
                        else:
                            penalties += 1
                            score -= 1
                        # пере-растянутость
                        if dist >= 2.5:
                            penalties += 1
                            score -= 1
                    else:
                        if dist <= 0:
                            score += 1  # цена ниже VWAP = поддержка шорта
                        else:
                            penalties += 1
                            score -= 1
                        if dist <= -2.5:
                            penalties += 1
                            score -= 1
        except Exception:
            pass
        
        # 4. Смарт-мани индикаторы (-15 to +25) — УСИЛЕНЫ!
        # Это КЛЮЧЕВЫЕ метрики — институционалы и крупные игроки
        oi_trend = smart_money.get("oi_trend", "neutral")
        oi_delta = smart_money.get("oi_delta", 0.0)
        
        # OI растет в нужном направлении (увеличены веса!)
        if "Long" in signal.direction and oi_trend == "increasing":
            score += 8  # Было 5
            if abs(oi_delta) > 10:
                score += 4  # Было 2
            if abs(oi_delta) > 20:
                score += 3  # Сильный рост OI
        elif "Short" in signal.direction and oi_trend == "decreasing":
            score += 8
            if abs(oi_delta) > 10:
                score += 4
            if abs(oi_delta) > 20:
                score += 3
        elif oi_trend == "neutral":
            score += 1
        # ШТРАФ если OI против направления
        elif "Long" in signal.direction and oi_trend == "decreasing":
            penalties += 6
            score -= 6
        elif "Short" in signal.direction and oi_trend == "increasing":
            penalties += 6
            score -= 6
        
        # OI-Price Divergence анализ (усилен)
        if features.raw and "oi_history" in features.raw:
            oi_history = features.raw["oi_history"]
            price_history = features.df["close"].tail(len(oi_history)).values if len(oi_history) > 0 else []
            if len(oi_history) >= 5 and len(price_history) >= 5:
                oi_trend_value = (oi_history[-1] - oi_history[0]) / oi_history[0] if oi_history[0] > 0 else 0
                price_trend_value = (price_history[-1] - price_history[0]) / price_history[0] if price_history[0] > 0 else 0
                
                if "Long" in signal.direction:
                    if price_trend_value > 0 and oi_trend_value < -0.05:
                        penalties += 8  # Было 5 — дивергенция опасна
                        score -= 8
                    elif price_trend_value < 0 and oi_trend_value > 0.05:
                        score += 5  # Было 3 — накопление при падении
                else:
                    if price_trend_value < 0 and oi_trend_value > 0.05:
                        penalties += 8
                        score -= 8
                    elif price_trend_value > 0 and oi_trend_value < -0.05:
                        score += 5
        
        # Funding rate (увеличены веса!)
        if smart_money["funding_rate"] is not None:
            fr = smart_money["funding_rate"]
            # Отрицательный funding для лонга = все шортят = идеально!
            if "Long" in signal.direction and fr <= -0.0001:
                score += 6  # Было 3
            elif "Long" in signal.direction and fr <= 0:
                score += 4
            elif "Short" in signal.direction and fr >= 0.0001:
                score += 6
            elif "Short" in signal.direction and fr >= 0:
                score += 4
            # Штраф за неблагоприятный funding (увеличен)
            elif "Long" in signal.direction and fr > 0.0003:
                penalties += 5  # Было 3
                score -= 5
            elif "Short" in signal.direction and fr < -0.0003:
                penalties += 5
                score -= 5

        # ΔFunding — дополнительный smart-money фактор (НЕ отдельный сигнал)
        # Идея: ускорение funding против толпы поддерживает контрариан/перекос.
        dfr = smart_money.get("funding_delta")
        if dfr is not None:
            try:
                dfr = float(dfr)
                if "Long" in signal.direction:
                    if dfr < -0.00005:
                        score += 2
                    elif dfr > 0.00005:
                        penalties += 2
                        score -= 2
                else:
                    if dfr > 0.00005:
                        score += 2
                    elif dfr < -0.00005:
                        penalties += 2
                        score -= 2
            except Exception:
                pass
        
        # Long/Short ratio (увеличены веса!)
        if smart_money["long_short_ratio"] is not None:
            ls = smart_money["long_short_ratio"]
            # Контрариан сигналы — все шортят = покупаем
            if "Long" in signal.direction:
                if ls < 0.7:
                    score += 6  # Было 3 — сильно шортят
                elif ls < 0.9:
                    score += 4
                elif ls > 1.3:
                    penalties += 4  # Все лонгуют — опасно
                    score -= 4
            else:  # Short
                if ls > 1.3:
                    score += 6  # Все лонгуют = шортим
                elif ls > 1.1:
                    score += 4
                elif ls < 0.7:
                    penalties += 4
                    score -= 4
        
        # 5. Объем (0-5 баллов, было 10)
        volume_spikes = sum(1 for v in mtf_analysis.volume_spikes.values() if v)
        if volume_spikes >= 2:
            score += 5
        elif volume_spikes >= 1:
            score += 3
        
        # 6. Новости (-5 to +10)
        news_pulse = features.raw.get("news_pulse") if features.raw else None
        
        # Базовый score от важности (уменьшен)
        score += min(news_score * 0.5, 5)  # Было min(news_score, 15)
        
        if news_pulse:
            if news_pulse.sentiment == "bullish":
                if "Long" in signal.direction:
                    score += 3
                else:
                    penalties += 5
                    score -= 5  # Позитивные новости против шорта
            elif news_pulse.sentiment == "bearish":
                if "Short" in signal.direction:
                    score += 3
                else:
                    penalties += 5
                    score -= 5  # Негативные новости против лонга
            
            if news_pulse.category == "regulation" and news_pulse.importance >= 4:
                score += 2 if news_pulse.sentiment != "neutral" else 0
            elif news_pulse.category == "hack" and "Short" in signal.direction:
                score += 3
        
        # 7. Coinalyze метрики (0-5 баллов, было 10)
        if coinalyze_metrics:
            oi_speed = float(coinalyze_metrics.get("oi_speed", 0.0))
            score += max(min(oi_speed / 3, 3), -3)  # Уменьшено
            if coinalyze_metrics.get("liquidations_15m", 0) > 1_000_000:
                score += 2
        
        # 8. ORDER FLOW (-15 to +12)
        order_flow = features.raw.get("order_flow") if features.raw else None
        if order_flow and isinstance(order_flow, OrderFlowMetrics):
            # ШТРАФ ЗА НИЗКУЮ ЛИКВИДНОСТЬ
            if getattr(order_flow, 'is_low_liquidity', False):
                penalties += 10
                score -= 10
                logging.debug(f"Low liquidity penalty applied to {signal.symbol}")
            
            if "Long" in signal.direction:
                if order_flow.imbalance_score > 30:
                    score += 8
                elif order_flow.imbalance_score > 15:
                    score += 5
                elif order_flow.imbalance_score < -20:
                    penalties += 8
                    score -= 8  # Дисбаланс против нас
            else:
                if order_flow.imbalance_score < -30:
                    score += 8
                elif order_flow.imbalance_score < -15:
                    score += 5
                elif order_flow.imbalance_score > 20:
                    penalties += 8
                    score -= 8
            
            if order_flow.is_super_anomaly:
                score += 4
            elif order_flow.is_anomaly:
                score += 2
            
            if "Long" in signal.direction and order_flow.cvd_trend == "buying":
                score += 2
            elif "Short" in signal.direction and order_flow.cvd_trend == "selling":
                score += 2

        # 8b. LIQUIDATIONS (WS) — режим/риск (НЕ триггер входа)
        # Используем ТОЛЬКО как volatility/risk regime: штрафы к confidence при всплесках.
        if getattr(self.config, "features", None) and self.config.features.use_liquidations_ws:
            liq_ws = features.raw.get("liq_ws") if features.raw else None
            if isinstance(liq_ws, dict):
                try:
                    w5 = liq_ws.get("5m") or {}
                    w15 = liq_ws.get("15m") or {}
                    total_5m = float(w5.get("total_notional", 0.0))
                    total_15m = float(w15.get("total_notional", 0.0))
                    cnt_15m = int(w15.get("count", 0))
                    imb_15m = float(w15.get("imbalance", 0.0))

                    # Спайки = рост риска / волатильный режим → режем confidence
                    if total_5m >= 8_000_000:
                        penalties += 6
                        score -= 6
                    elif total_5m >= 3_000_000:
                        penalties += 3
                        score -= 3
                    elif total_5m >= 1_500_000:
                        penalties += 2
                        score -= 2

                    # Длинное окно: если очень высокий notional → доп.штраф
                    if total_15m >= 15_000_000:
                        penalties += 4
                        score -= 4

                    # Очень много ликвидаций по количеству — тоже риск
                    if cnt_15m >= 200:
                        penalties += 3
                        score -= 3
                    elif cnt_15m >= 80:
                        penalties += 2
                        score -= 2

                    # Сильный перекос ликвидаций (imbalance) — режим "хлыстов" → минус confidence
                    if abs(imb_15m) >= 0.7:
                        penalties += 2
                        score -= 2
                except Exception:
                    pass
        
        # 9. ORDER BLOCKS (0-8 баллов, было 15)
        order_blocks = features.raw.get("order_blocks") if features.raw else None
        if order_blocks and isinstance(order_blocks, OrderBlockAnalysis):
            if "Long" in signal.direction:
                if order_blocks.nearest_bullish:
                    ob_distance = (signal.entry_price - order_blocks.nearest_bullish.high) / signal.entry_price
                    if ob_distance < 0.02:
                        score += 5  # Было 10
                    elif ob_distance < 0.05:
                        score += 3
                    
                    if order_blocks.nearest_bullish.strength >= 7:
                        score += 3  # Было 5
                    elif order_blocks.nearest_bullish.strength >= 5:
                        score += 2
                
                if order_blocks.nearest_bearish:
                    ob_distance = (order_blocks.nearest_bearish.low - signal.entry_price) / signal.entry_price
                    if ob_distance < 0.01:
                        penalties += 3
                        score -= 3
            else:
                if order_blocks.nearest_bearish:
                    ob_distance = (order_blocks.nearest_bearish.low - signal.entry_price) / signal.entry_price
                    if ob_distance < 0.02:
                        score += 5
                    elif ob_distance < 0.05:
                        score += 3
                    
                    if order_blocks.nearest_bearish.strength >= 7:
                        score += 3
                    elif order_blocks.nearest_bearish.strength >= 5:
                        score += 2
                
                if order_blocks.nearest_bullish:
                    ob_distance = (signal.entry_price - order_blocks.nearest_bullish.high) / signal.entry_price
                    if ob_distance < 0.01:
                        penalties += 3
                        score -= 3
        
        # 10. LIQUIDATION BIAS (-5 to +8)
        liq_analysis = features.raw.get("liq_analysis") if features.raw else None
        if liq_analysis and isinstance(liq_analysis, LiquidationAnalysis):
            if liq_analysis.bias == "hunt_longs" and "Short" in signal.direction:
                score += 8  # Было 10
            elif liq_analysis.bias == "hunt_shorts" and "Long" in signal.direction:
                score += 8
            elif liq_analysis.bias == "hunt_longs" and "Long" in signal.direction:
                penalties += 5
                score -= 5  # Было -8
            elif liq_analysis.bias == "hunt_shorts" and "Short" in signal.direction:
                penalties += 5
                score -= 5

        # (WS Liquidations modifiers handled выше в одном месте; не дублируем)
        
        # 11. SESSION ANALYSIS (-8 to +5)
        session_info = features.raw.get("session_info") if features.raw else None
        if session_info and isinstance(session_info, SessionInfo):
            if session_info.recommended_action == "trade":
                if session_info.volatility_expected in ("high", "extreme"):
                    score += 3  # Было 8/5
                elif session_info.volatility_expected == "medium":
                    score += 2
            elif session_info.recommended_action == "caution":
                penalties += 2
                score -= 2
            elif session_info.recommended_action == "avoid":
                penalties += 8
                score -= 8  # Было -12
            
            if session_info.current_session == "overlap_eu_us":
                score += 5  # Было 8
            elif session_info.current_session in ("us", "europe"):
                score += 3  # Было 5
            elif session_info.current_session == "asia":
                score += 1
            
            if session_info.current_session == "weekend":
                penalties += 5
                score -= 5

        # (WS Liquidations modifiers handled выше в одном месте; не дублируем)
        
        # 12. R:R бонус (0-8 баллов, было 15)
        risk = abs(signal.entry_price - signal.stop_loss)
        reward = abs(signal.take_profit - signal.entry_price)
        rr = reward / risk if risk > 0 else 0
        if rr >= 2.5:
            score += 8
        elif rr >= 2.0:
            score += 6
        elif rr >= 1.5:
            score += 4
        elif rr >= 1.3:
            score += 2
        
        # (MACD/BB modifiers handled выше в одном месте; не дублируем)

        # 14. Fear & Greed (market regime modifier, feature-flag)
        if getattr(self.config, "features", None) and self.config.features.use_fear_greed:
            fng = features.raw.get("fear_greed") if features.raw else None
            try:
                value = int(getattr(fng, "value", fng.get("value")))  # type: ignore[union-attr]
            except Exception:
                value = -1
            if 0 <= value <= 100:
                # Risk regime: extremes penalize the crowded side
                if value >= 75:  # Extreme Greed
                    penalties += 1
                    score -= 1
                    if "Long" in signal.direction:
                        penalties += 2
                        score -= 2
                    else:
                        score += 1
                elif value <= 25:  # Extreme Fear
                    penalties += 1
                    score -= 1
                    if "Short" in signal.direction:
                        penalties += 2
                        score -= 2
                    else:
                        score += 1

        # Логируем штрафы для отладки
        if penalties > 10:
            logging.debug(f"Score penalties for {signal.symbol}: -{penalties:.1f}")
        
        # Финальный score: ограничиваем 0-100
        final_score = max(0, min(100, score))
        signal.confidence = final_score
        return final_score

    def _news_score(self, symbol: str, pulses: Optional[List[NewsPulse]]) -> Tuple[float, Optional[str], Optional[NewsPulse]]:
        """
        Анализирует новости для символа и возвращает:
        - score: влияние на уверенность (0-20)
        - note: текст для reasoning
        - pulse: лучшая новость для отображения
        """
        if not pulses:
            logging.debug(f"📰 {symbol}: новостей не загружено")
            return 0.0, "📰 Новостей нет", None
        
        logging.debug(f"📰 {symbol}: анализируем {len(pulses)} новостей")
        symbol_key = symbol.replace("USDT", "").replace("USD", "").lower()
        best_pulse: Optional[NewsPulse] = None
        market_pulse: Optional[NewsPulse] = None  # Лучшая общерыночная новость
        
        # Сначала ищем новости конкретно по символу
        for pulse in pulses:
            age_minutes = (datetime.now(timezone.utc) - pulse.timestamp).total_seconds() / 60
            if age_minutes > 120:  # Расширили до 2 часов
                continue
            
            text_lower = pulse.text.lower()
            symbols_lower = [s.lower() for s in pulse.symbols]
            
            # Проверяем упоминание символа
            if symbol_key in text_lower or symbol_key in symbols_lower:
                if not best_pulse or pulse.importance > best_pulse.importance:
                    best_pulse = pulse
            
            # Параллельно собираем общерыночные новости
            market_keywords = ["btc", "bitcoin", "crypto", "market", "sec", "etf", "fed", "regulation", "халвинг", "halving"]
            if age_minutes <= 90 and pulse.importance >= 2:  # Более свежие и не только топ-важные
                if any(kw in text_lower for kw in market_keywords):
                    if not market_pulse or pulse.importance > market_pulse.importance:
                        market_pulse = pulse
        
        # Если нет новостей по символу, используем общерыночные
        if not best_pulse:
            best_pulse = market_pulse
        
        if not best_pulse:
            logging.debug(f"📰 {symbol}: релевантных новостей не найдено из {len(pulses)}")
            return 0.0, f"📰 Нет значимых новостей (проверено {len(pulses)})", None
        
        # Логируем найденную новость
        logging.info(f"📰 {symbol}: найдена новость [{best_pulse.sentiment}/{best_pulse.category}] от {best_pulse.source}: {best_pulse.text[:50]}...")
        
        # Расчет score с учетом sentiment и важности
        base_boost = 5.0 * best_pulse.importance  # 5-25 баллов
        
        # Модификатор за sentiment
        sentiment_modifier = 1.0
        if best_pulse.sentiment == "bullish":
            sentiment_modifier = 1.2  # +20% за позитив
        elif best_pulse.sentiment == "bearish":
            sentiment_modifier = 1.2  # +20% за негатив (тоже важно!)
        
        # Модификатор за категорию
        category_boost = {
            "regulation": 1.3,    # SEC/ETF новости очень важны
            "institutional": 1.2, # Крупные игроки
            "hack": 1.5,          # Хаки критичны
            "listing": 1.1,       # Листинги
            # LLM categories (News Layer)
            "ETF": 1.3,
            "exchange": 1.2,
            "macro": 1.15,
            "protocol": 1.1,
            "other": 1.0,
        }.get(best_pulse.category, 1.0)

        # Severity (0..100) from LLM: увеличивает/уменьшает влияние, но не делает "отдельный сигнал".
        try:
            sev = int(getattr(best_pulse, "severity", 0) or 0)
            if sev >= 80:
                category_boost *= 1.15
            elif sev >= 60:
                category_boost *= 1.08
        except Exception:
            pass
        
        # Модификатор за свежесть
        age_minutes = (datetime.now(timezone.utc) - best_pulse.timestamp).total_seconds() / 60
        if age_minutes < 30:
            category_boost *= 1.3  # Очень свежая новость
        elif age_minutes < 60:
            category_boost *= 1.1
        
        boost = min(20.0, base_boost * sentiment_modifier * category_boost)
        note = f"📰 {best_pulse.category.upper()}: {best_pulse.text[:70]}..."
        
        return boost, note, best_pulse

    def _log_diagnostics(self, candidates: List[CandidateScore], limit: int = 5) -> None:
        if not candidates:
            logging.warning("SignalEngine: _log_diagnostics called with empty candidates list")
            return
        top = sorted(candidates, key=lambda c: c.score, reverse=True)[:limit]
        logging.info("=" * 60)
        logging.info(f"SignalEngine DIAGNOSTIC: Top {len(top)} candidates")
        logging.info("=" * 60)
        for i, candidate in enumerate(top, 1):
            signal = candidate.signal
            rr = self._calc_rr(signal)
            tp_pct = ((signal.take_profit - signal.entry_price) / signal.entry_price) * 100 if signal.entry_price else 0
            reasons = "; ".join(signal.reasoning[:3]) if signal.reasoning else "none"
            logging.info(
                "[%d] %s | score=%.1f | dir=%s | rr=%.2f | tp≈%.1f%% | %s",
                i,
                candidate.symbol,
                candidate.score,
                signal.direction,
                rr,
                tp_pct,
                reasons,
            )
        logging.info("=" * 60)

    async def _create_forced_signal(self, symbol: str, news_pulses: Optional[List[NewsPulse]]) -> Optional[TradingSignal]:
        """
        Создает форсированный сигнал на основе базовых данных символа.
        Используется как последний резерв, когда все остальные методы не дали результата.
        """
        try:
            logging.info(f"SignalEngine: {symbol} → создание форсированного сигнала...")
            
            # Получаем базовые данные
            primary_tf = self.config.multi_timeframes.primary
            candles = await self.bybit.fetch_ohlcv(symbol, interval=primary_tf, limit=200)
            if not candles or len(candles) < 50:
                return None
            
            features = await self._get_features_for_timeframe(symbol, primary_tf)
            if not features:
                return None
            
            # Определяем направление на основе простых правил
            direction = None
            if features.trend_bias == "bullish" and features.rsi < 75:
                direction = "Long Buy"
            elif features.trend_bias == "bearish" and features.rsi > 25:
                direction = "Short Sell"
            else:
                # Если нет четкого тренда, выбираем на основе RSI
                if features.rsi < 50:
                    direction = "Long Buy"
                else:
                    direction = "Short Sell"
            
            entry = float(features.df["close"].iloc[-1])
            atr = features.atr
            
            # Минимальные требования для TP/SL
            # TP1: 60% профита (ближний)
            tp1_price_delta = self.config.thresholds.min_tp_pct / self.config.leverage  # 1.2% цены
            # TP2: 100% профита (дальний)  
            tp2_price_delta = tp1_price_delta * 1.7  # ~100% профита
            price_sl_delta = 0.01 / self.config.leverage  # Фиксированный SL 1% депозита
            
            if direction == "Long Buy":
                take_profit = entry * (1 + tp1_price_delta)
                take_profit_2 = entry * (1 + tp2_price_delta)
                stop_loss = entry * (1 - price_sl_delta)
            else:
                take_profit = entry * (1 - tp1_price_delta)
                take_profit_2 = entry * (1 - tp2_price_delta)
                stop_loss = entry * (1 + price_sl_delta)
            
            reasoning = [
                "⚠️ ФОРСИРОВАННЫЙ СИГНАЛ",
                f"Trend {features.trend_bias}",
                f"RSI {features.rsi:.1f}",
                f"ADX {features.adx:.1f}",
            ]
            
            signal = TradingSignal(
                symbol=symbol,
                direction=direction,
                order_type="Market",
                mode="Cross margin",
                leverage=self.config.leverage,
                deposit_usdt=self.config.base_deposit_usdt,
                position_pct=self.config.position_pct,
                entry_price=entry,
                take_profit=take_profit,
                take_profit_2=take_profit_2,
                stop_loss=stop_loss,
                confidence=25.0,  # Низкая уверенность для форсированного сигнала
                reasoning=reasoning,
                timeframe=primary_tf,
                raw={"forced": True},
            )
            
            logging.info(f"SignalEngine: {symbol} ✅ FORCED SIGNAL CREATED - {direction}")
            return signal
            
        except Exception as exc:
            logging.error(f"SignalEngine: {symbol} ❌ failed to create forced signal: {exc}")
            return None

    def _calculate_potential_movement(
        self,
        df: pd.DataFrame,
        direction: str,
        entry: float,
        atr: float,
        mtf_analysis: MultiTimeframeAnalysis,
        features: Optional[FeatureBundle] = None
    ) -> float:
        """
        ПРОФЕССИОНАЛЬНЫЙ расчет реального потенциала движения на основе:
        - Swing points (разворотные точки)
        - Уровней поддержки/сопротивления (улучшенные)
        - Фибоначчи уровней
        - ATR
        - Структуры рынка (BOS - Break of Structure)
        - Исторических экстремумов
        
        Returns:
            Потенциал движения в долях от цены входа (например, 0.02 = 2%)
        """
        potentials = []
        
        # 0. ПРОФЕССИОНАЛЬНЫЙ АНАЛИЗ: Volume Profile и психологические уровни
        try:
            volume_profile = calculate_volume_profile(df, num_bins=50, lookback=100)
            if volume_profile:
                logging.info(f"📊 Volume Profile: POC={volume_profile.poc:.2f}, VA High={volume_profile.value_area_high:.2f}, VA Low={volume_profile.value_area_low:.2f}")
                # Сохраняем для использования в TP расчётах
                if features.raw is None:
                    features.raw = {}
                features.raw["volume_profile"] = {
                    "poc": volume_profile.poc,
                    "va_high": volume_profile.value_area_high,
                    "va_low": volume_profile.value_area_low,
                }
            else:
                logging.debug("Volume Profile: недостаточно данных")
        except Exception as e:
            logging.warning(f"Volume Profile calculation failed: {e}")
            volume_profile = None
        
        try:
            price_range = (df["low"].min(), df["high"].max())
            psychological_levels = find_psychological_levels(entry, price_range)
            if psychological_levels and psychological_levels.levels:
                nearest_above_str = f"{psychological_levels.nearest_above:.2f}" if psychological_levels.nearest_above is not None else "None"
                nearest_below_str = f"{psychological_levels.nearest_below:.2f}" if psychological_levels.nearest_below is not None else "None"
                logging.info(f"🎯 Психологические уровни: найдено {len(psychological_levels.levels)}, ближайший выше={nearest_above_str}, ниже={nearest_below_str}")
                # Сохраняем для использования в TP расчётах
                if features.raw is None:
                    features.raw = {}
                features.raw["psych_levels"] = {
                    "nearest_above": psychological_levels.nearest_above,
                    "nearest_below": psychological_levels.nearest_below,
                    "levels": psychological_levels.levels,
                }
        except Exception as e:
            logging.warning(f"Psychological levels calculation failed: {e}")
            psychological_levels = PsychologicalLevels(levels=[], nearest_above=None, nearest_below=None)

        # VWAP levels as contextual targets/support (feature-flagged)
        vwap_levels = {}
        try:
            if features and features.raw and getattr(self.config, "features", None) and self.config.features.use_vwap:
                vwap_levels = features.raw.get("vwap_levels") or {}
        except Exception:
            vwap_levels = {}

        # 0b. VWAP / Anchored VWAP — contextual levels (не фильтр входа)
        vwap_levels = {}
        if getattr(self.config, "features", None) and self.config.features.use_vwap:
            try:
                # VWAP по последним 100 свечам
                vwap_df = df.tail(100)
                tp = (vwap_df["high"] + vwap_df["low"] + vwap_df["close"]) / 3.0
                vol = vwap_df["volume"].replace(0, 0.0)
                denom = float(vol.sum())
                vwap_val = float((tp * vol).sum() / denom) if denom > 0 else float(vwap_df["close"].iloc[-1])
                vwap_levels["vwap"] = vwap_val
            except Exception:
                pass
        
        # 1. Анализ Swing Points (разворотные точки) - ПРОФЕССИОНАЛЬНЫЙ ПОДХОД
        swing_highs_idx = _swing_highs(df, w=3)
        swing_lows_idx = _swing_lows(df, w=3)

        if getattr(self.config, "features", None) and self.config.features.use_vwap:
            try:
                # Anchored VWAP от последнего swing low/high (в зависимости от направления)
                def anchored_vwap(anchor_i: int) -> float:
                    adf = df.iloc[anchor_i:].copy()
                    tp2 = (adf["high"] + adf["low"] + adf["close"]) / 3.0
                    vol2 = adf["volume"].replace(0, 0.0)
                    denom2 = float(vol2.sum())
                    return float((tp2 * vol2).sum() / denom2) if denom2 > 0 else float(adf["close"].iloc[-1])

                if swing_lows_idx:
                    vwap_levels["anchored_from_swing_low"] = anchored_vwap(int(swing_lows_idx[-1]))
                if swing_highs_idx:
                    vwap_levels["anchored_from_swing_high"] = anchored_vwap(int(swing_highs_idx[-1]))
            except Exception:
                pass

        # Сохраняем уровни VWAP в features.raw для использования в TP/оценках
        if vwap_levels and features is not None:
            if features.raw is None:
                features.raw = {}
            features.raw["vwap_levels"] = vwap_levels
        
        if "Long" in direction:
            # Для лонга ищем swing highs выше текущей цены
            swing_highs_prices = [df["high"].iloc[i] for i in swing_highs_idx if df["high"].iloc[i] > entry]
            if swing_highs_prices:
                nearest_swing_high = min(swing_highs_prices)
                swing_potential = (nearest_swing_high - entry) / entry
                potentials.append(swing_potential)
                logging.debug(f"Swing high potential: {swing_potential*100:.2f}%")
        else:  # Short
            # Для шорта ищем swing lows ниже текущей цены
            swing_lows_prices = [df["low"].iloc[i] for i in swing_lows_idx if df["low"].iloc[i] < entry]
            if swing_lows_prices:
                nearest_swing_low = max(swing_lows_prices)
                swing_potential = (entry - nearest_swing_low) / entry
                potentials.append(swing_potential)
                logging.debug(f"Swing low potential: {swing_potential*100:.2f}%")
        
        # 2. ПРОФЕССИОНАЛЬНЫЕ уровни S/R (Volume Profile + психологические + множественные тесты)
        strong_levels = find_strong_support_resistance(
            df,
            volume_profile=volume_profile,
            psychological_levels=psychological_levels,
            window=10,
            num_levels=5
        )
        
        if "Long" in direction:
            # Для лонга ищем сопротивления выше текущей цены
            resistances = [(level, strength) for level, strength in strong_levels if level > entry]
            if resistances:
                # Берем ближайший сильный уровень
                nearest_resistance, strength = min(resistances, key=lambda x: x[0])
                resistance_potential = (nearest_resistance - entry) / entry
                # Усиливаем потенциал на основе силы уровня
                if strength >= 3:
                    resistance_potential *= 1.15
                elif strength >= 2:
                    resistance_potential *= 1.1
                potentials.append(resistance_potential)
                logging.debug(f"Strong resistance level: {nearest_resistance:.2f} (strength={strength:.1f})")
            
            # Volume Profile: Value Area High как потенциальная цель
            if volume_profile and volume_profile.value_area_high > entry:
                vp_potential = (volume_profile.value_area_high - entry) / entry
                potentials.append(vp_potential)
                logging.info(f"📊 Volume Profile VA High: {volume_profile.value_area_high:.2f} (потенциал={vp_potential*100:.2f}%)")
            
            # Психологические уровни
            if psychological_levels and psychological_levels.nearest_above:
                psych_potential = (psychological_levels.nearest_above - entry) / entry
                potentials.append(psych_potential)
                logging.info(f"🎯 Психологический уровень: {psychological_levels.nearest_above:.2f} (потенциал={psych_potential*100:.2f}%)")

            # VWAP / anchored VWAP как цели/контекст
            for lvl in [vwap_levels.get("vwap"), vwap_levels.get("anchored_from_swing_low"), vwap_levels.get("anchored_from_swing_high")]:
                if lvl and float(lvl) > entry:
                    potentials.append((float(lvl) - entry) / entry)
        else:  # Short
            # Для шорта ищем поддержки ниже текущей цены
            supports = [(level, strength) for level, strength in strong_levels if level < entry]
            if supports:
                nearest_support, strength = max(supports, key=lambda x: x[0])
                support_potential = (entry - nearest_support) / entry
                if strength >= 3:
                    support_potential *= 1.15
                elif strength >= 2:
                    support_potential *= 1.1
                potentials.append(support_potential)
                logging.debug(f"Strong support level: {nearest_support:.2f} (strength={strength:.1f})")
            
            # Volume Profile: Value Area Low как потенциальная цель
            if volume_profile and volume_profile.value_area_low < entry:
                vp_potential = (entry - volume_profile.value_area_low) / entry
                potentials.append(vp_potential)
                logging.info(f"📊 Volume Profile VA Low: {volume_profile.value_area_low:.2f} (потенциал={vp_potential*100:.2f}%)")
            
            # Психологические уровни
            if psychological_levels and psychological_levels.nearest_below:
                psych_potential = (entry - psychological_levels.nearest_below) / entry
                potentials.append(psych_potential)
                logging.info(f"🎯 Психологический уровень: {psychological_levels.nearest_below:.2f} (потенциал={psych_potential*100:.2f}%)")

            for lvl in [vwap_levels.get("vwap"), vwap_levels.get("anchored_from_swing_low"), vwap_levels.get("anchored_from_swing_high")]:
                if lvl and float(lvl) < entry:
                    potentials.append((entry - float(lvl)) / entry)
        
        # 3. Фибоначчи уровни (расширения для TP)
        if swing_highs_idx and swing_lows_idx:
            last_swing_high = df["high"].iloc[swing_highs_idx[-1]] if swing_highs_idx else entry
            last_swing_low = df["low"].iloc[swing_lows_idx[-1]] if swing_lows_idx else entry
            swing_range = abs(last_swing_high - last_swing_low)
            
            if "Long" in direction and swing_range > 0:
                # Фибоначчи расширения: 1.272, 1.414, 1.618, 2.0
                fib_levels = [1.272, 1.414, 1.618, 2.0]
                fib_targets = [last_swing_low + swing_range * fib for fib in fib_levels]
                fib_targets_above = [t for t in fib_targets if t > entry]
                if fib_targets_above:
                    nearest_fib = min(fib_targets_above)
                    fib_potential = (nearest_fib - entry) / entry
                    potentials.append(fib_potential)
            elif "Short" in direction and swing_range > 0:
                fib_levels = [1.272, 1.414, 1.618, 2.0]
                fib_targets = [last_swing_high - swing_range * fib for fib in fib_levels]
                fib_targets_below = [t for t in fib_targets if t < entry]
                if fib_targets_below:
                    nearest_fib = max(fib_targets_below)
                    fib_potential = (entry - nearest_fib) / entry
                    potentials.append(fib_potential)
        
        # 4. ATR-базированный потенциал (учитываем волатильность)
        atr_potential = (atr * 4.0) / entry  # 4 ATR для сильного движения
        potentials.append(atr_potential)

        # 4b. VWAP как потенциальная цель/уровень контекста
        if vwap_levels:
            try:
                for _, lvl in vwap_levels.items():
                    lvl = float(lvl)
                    if "Long" in direction and lvl > entry:
                        potentials.append((lvl - entry) / entry)
                    elif "Short" in direction and lvl < entry:
                        potentials.append((entry - lvl) / entry)
            except Exception:
                pass
        
        # 5. Структура рынка (BOS - Break of Structure)
        bos = detect_bos(df)
        if bos:
            if bos.kind == "bull" and "Long" in direction:
                # Бычий пробой структуры - увеличиваем потенциал
                if potentials:
                    potentials[-1] *= 1.15
            elif bos.kind == "bear" and "Short" in direction:
                if potentials:
                    potentials[-1] *= 1.15
        
        # 6. Ликвидационные кластеры (из Coinalyze) - ПРОФЕССИОНАЛЬНЫЙ ПОДХОД
        # Используем уровни ликвидаций как потенциальные цели
        liquidation_clusters = features.raw.get("liquidation_clusters", []) if features.raw else []
        if liquidation_clusters:
            for liq_price, liq_amount in liquidation_clusters:
                if "Long" in direction and liq_price > entry:
                    # Для лонга ищем кластеры ликвидаций выше (цели для TP)
                    liq_potential = (liq_price - entry) / entry
                    # Усиливаем если большой объем ликвидаций
                    if liq_amount > 1000000:  # Больше 1M USDT
                        liq_potential *= 1.1
                    potentials.append(liq_potential)
                    logging.info(f"💥 Ликвидационный кластер: цена={liq_price:.2f}, объем={liq_amount:.0f} USDT (потенциал={liq_potential*100:.2f}%)")
                elif "Short" in direction and liq_price < entry:
                    # Для шорта ищем кластеры ликвидаций ниже
                    liq_potential = (entry - liq_price) / entry
                    if liq_amount > 1000000:
                        liq_potential *= 1.1
                    potentials.append(liq_potential)
                    logging.info(f"💥 Ликвидационный кластер: цена={liq_price:.2f}, объем={liq_amount:.0f} USDT (потенциал={liq_potential*100:.2f}%)")
        
        # 7. Исторические экстремумы (fallback)
        if "Long" in direction:
            recent_high = df["high"].tail(100).max()
            if recent_high > entry:
                historical_potential = (recent_high - entry) / entry
                potentials.append(historical_potential)
        else:
            recent_low = df["low"].tail(100).min()
            if recent_low < entry:
                historical_potential = (entry - recent_low) / entry
                potentials.append(historical_potential)
        
        # Берем МАКСИМАЛЬНЫЙ потенциал из всех методов
        if not potentials:
            # Если ничего не нашли, используем минимальный ATR
            potential = atr_potential
        else:
            potential = max(potentials)
        
        # Учитываем силу тренда на разных таймфреймах
        avg_adx = sum(mtf_analysis.adx_values.values()) / len(mtf_analysis.adx_values) if mtf_analysis.adx_values else 0
        if avg_adx > 30:
            # Сильный тренд - увеличиваем потенциал
            potential *= 1.2
        elif avg_adx > 25:
            potential *= 1.1
        
        # Ограничиваем разумными пределами (максимум 10% движения цены = 500% профита с 50x)
        potential = min(potential, 0.10)
        
        # ПРОФЕССИОНАЛЬНОЕ ЛОГИРОВАНИЕ для отладки
        actual_profit_pct = potential * self.config.leverage * 100
        logging.info(
            f"🎯 ПРОФЕССИОНАЛЬНЫЙ АНАЛИЗ ПОТЕНЦИАЛА: "
            f"методов={len(potentials)}, "
            f"макс_потенциал={potential*100:.2f}% цены, "
            f"профит={actual_profit_pct:.1f}% с {self.config.leverage}x, "
            f"ADX={avg_adx:.1f}, "
            f"VP={'✅' if volume_profile else '❌'}, "
            f"Psych={'✅' if psychological_levels.levels else '❌'}, "
            f"Liq={'✅' if liquidation_clusters else '❌'}"
        )
        
        return potential

    @staticmethod
    def _calc_rr(signal: TradingSignal) -> float:
        risk = abs(signal.entry_price - signal.stop_loss)
        reward = abs(signal.take_profit - signal.entry_price)
        return reward / risk if risk else 0.0
