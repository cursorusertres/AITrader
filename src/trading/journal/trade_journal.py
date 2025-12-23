from __future__ import annotations

import json
import logging
import uuid
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.trading.models import TradingSignal


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(dt: str) -> datetime:
    return datetime.fromisoformat(dt.replace("Z", "+00:00"))


@dataclass
class TradeRecord:
    trade_id: str
    created_at: str
    opened_at: str
    closed_at: Optional[str]
    status: str  # open | tp1_hit | failed | closed

    symbol: str
    direction: str
    leverage: int
    entry_price: float
    tp1: Optional[float]
    sl: Optional[float]

    # live tracking
    last_price: Optional[float]
    last_update_at: Optional[str]
    max_price_seen: Optional[float]
    min_price_seen: Optional[float]

    # outcome
    exit_price: Optional[float]
    pnl_leveraged_pct: Optional[float]  # % of margin/position (price% * leverage with sign)
    mae_pct: Optional[float]  # max adverse excursion in price %
    mfe_pct: Optional[float]  # max favorable excursion in price %
    duration_sec: Optional[int]
    fail_reason: Optional[str]

    # context snapshot (regimes/factors)
    context: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "trade_id": self.trade_id,
            "created_at": self.created_at,
            "opened_at": self.opened_at,
            "closed_at": self.closed_at,
            "status": self.status,
            "symbol": self.symbol,
            "direction": self.direction,
            "leverage": self.leverage,
            "entry_price": self.entry_price,
            "tp1": self.tp1,
            "sl": self.sl,
            "last_price": self.last_price,
            "last_update_at": self.last_update_at,
            "max_price_seen": self.max_price_seen,
            "min_price_seen": self.min_price_seen,
            "exit_price": self.exit_price,
            "pnl_leveraged_pct": self.pnl_leveraged_pct,
            "mae_pct": self.mae_pct,
            "mfe_pct": self.mfe_pct,
            "duration_sec": self.duration_sec,
            "fail_reason": self.fail_reason,
            "context": self.context,
        }

    @staticmethod
    def from_dict(d: Dict[str, Any]) -> "TradeRecord":
        tp1_val = d.get("tp1")
        sl_val = d.get("sl")
        return TradeRecord(
            trade_id=str(d["trade_id"]),
            created_at=str(d["created_at"]),
            opened_at=str(d["opened_at"]),
            closed_at=d.get("closed_at"),
            status=str(d.get("status", "open")),
            symbol=str(d["symbol"]),
            direction=str(d["direction"]),
            leverage=int(d["leverage"]),
            entry_price=float(d["entry_price"]),
            tp1=float(tp1_val) if tp1_val is not None and tp1_val != "" else None,
            sl=float(sl_val) if sl_val is not None and sl_val != "" else None,
            last_price=d.get("last_price"),
            last_update_at=d.get("last_update_at"),
            max_price_seen=d.get("max_price_seen"),
            min_price_seen=d.get("min_price_seen"),
            exit_price=d.get("exit_price"),
            pnl_leveraged_pct=d.get("pnl_leveraged_pct"),
            mae_pct=d.get("mae_pct"),
            mfe_pct=d.get("mfe_pct"),
            duration_sec=d.get("duration_sec"),
            fail_reason=d.get("fail_reason"),
            context=dict(d.get("context") or {}),
        )


class TradeJournal:
    """
    Журнал сделок без SQL: один JSON файл.
    Формат прост, можно выгружать/бэкапить/редактировать руками.
    """

    def __init__(self, path: str = "out/trades/trades.json") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> Dict[str, Any]:
        if not self.path.exists():
            return {"version": 1, "trades": []}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {"version": 1, "trades": []}

    def _save(self, data: Dict[str, Any]) -> None:
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def list_trades(self) -> List[TradeRecord]:
        data = self._load()
        out: List[TradeRecord] = []
        for t in data.get("trades") or []:
            if isinstance(t, dict):
                out.append(TradeRecord.from_dict(t))
        return out

    def create_from_signal(self, signal: TradingSignal, *, source: str, chat_id: Optional[int] = None) -> TradeRecord:
        now = _utc_now_iso()
        trade_id = uuid.uuid4().hex[:12]

        ctx: Dict[str, Any] = {"source": source}
        if chat_id is not None:
            ctx["chat_id"] = chat_id
        # Always store score for self-analysis
        try:
            ctx["confidence"] = float(signal.confidence)
        except Exception:
            pass

        # Pull some context from signal.raw if present (regimes/factors)
        try:
            raw = signal.raw or {}
            sm = raw.get("smart_money") or {}
            ctx["funding_rate"] = sm.get("funding_rate")
            ctx["funding_delta"] = sm.get("funding_delta")
            ctx["oi_delta"] = sm.get("oi_delta")
            ctx["oi_trend"] = sm.get("oi_trend")
            ctx["long_short_ratio"] = sm.get("long_short_ratio")
            # Liq WS
            liq_ws = raw.get("liq_ws") or {}
            if isinstance(liq_ws, dict):
                ctx["liq_ws_15m"] = liq_ws.get("15m")
            # Fear & Greed
            fng = raw.get("fear_greed")
            if fng:
                ctx["fear_greed"] = {
                    "value": getattr(fng, "value", None) if not isinstance(fng, dict) else fng.get("value"),
                    "classification": getattr(fng, "classification", None) if not isinstance(fng, dict) else fng.get("classification"),
                }
            # News pulse
            np = raw.get("news_pulse")
            if np:
                ctx["news"] = {
                    "source": getattr(np, "source", None),
                    "category": getattr(np, "category", None),
                    "sentiment": getattr(np, "sentiment", None),
                    "scope": getattr(np, "scope", None),
                    "severity": getattr(np, "severity", None),
                }

            # Session info (risk regime)
            si = raw.get("session_info")
            if si:
                ctx["session"] = {
                    "current": getattr(si, "current_session", None),
                    "volatility_expected": getattr(si, "volatility_expected", None),
                    "recommended_action": getattr(si, "recommended_action", None),
                }

            # MTF snapshot (trend consensus)
            mtf = raw.get("mtf_analysis")
            try:
                trends = getattr(mtf, "trends", None)
                if isinstance(trends, dict) and trends:
                    ctx["mtf"] = {
                        "trends": dict(trends),
                        "bullish_count": int(sum(1 for t in trends.values() if t == "bullish")),
                        "bearish_count": int(sum(1 for t in trends.values() if t == "bearish")),
                        "range_count": int(sum(1 for t in trends.values() if t == "range")),
                    }
            except Exception:
                pass

            # Order flow summary (microstructure)
            of = raw.get("order_flow")
            if of:
                ctx["order_flow"] = {
                    "imbalance_score": getattr(of, "imbalance_score", None),
                    "signal": getattr(of, "signal", None),
                    "cvd_trend": getattr(of, "cvd_trend", None),
                    "volume_ratio": getattr(of, "volume_ratio", None),
                    "is_low_liquidity": getattr(of, "is_low_liquidity", None),
                    "book_imbalance": getattr(of, "book_imbalance", None),
                }

            # Liquidation analysis snapshot
            la = raw.get("liq_analysis")
            if la:
                ctx["liq_analysis"] = {
                    "bias": getattr(la, "bias", None),
                }
        except Exception:
            pass

        rec = TradeRecord(
            trade_id=trade_id,
            created_at=now,
            opened_at=now,
            closed_at=None,
            status="open",
            symbol=signal.symbol,
            direction=signal.direction,
            leverage=int(signal.leverage),
            entry_price=float(signal.entry_price),
            tp1=float(signal.take_profit),
            sl=float(signal.stop_loss),
            last_price=None,
            last_update_at=None,
            max_price_seen=float(signal.entry_price),
            min_price_seen=float(signal.entry_price),
            exit_price=None,
            pnl_leveraged_pct=None,
            mae_pct=0.0,
            mfe_pct=0.0,
            duration_sec=None,
            fail_reason=None,
            context=ctx,
        )

        data = self._load()
        trades = data.get("trades") or []
        trades.append(rec.to_dict())
        data["trades"] = trades
        self._save(data)
        logging.info("TradeJournal: created trade_id=%s %s %s", trade_id, signal.symbol, signal.direction)
        return rec

    def backfill_from_signals_log(
        self,
        *,
        log_path: str = "logs/signals.log",
        date_from: str,
        date_to: str,
        assumed_leverage: int = 50,
    ) -> Tuple[int, int, int]:
        """
        Восстанавливает сделки по логам `logs/signals.log`.

        Используем только то, что реально стабильно есть в логах:
        - `✅ SIGNAL FOUND`: выбранный тикер + score/threshold
        - ближайший перед ним `✅ SIGNAL BUILT` по этому символу: direction + entry (+ TP1% как справка)

        Так как в `signals.log` часто нет точных TP1/SL цен, сохраняем `tp1=None`, `sl=None`,
        а проценты/оценки кладём в `context`.

        Returns: (added, skipped, errors)
        """
        dt_from = datetime.fromisoformat(date_from).replace(tzinfo=timezone.utc)
        dt_to = datetime.fromisoformat(date_to).replace(tzinfo=timezone.utc).replace(hour=23, minute=59, second=59)

        # Preload existing trades for dedupe
        existing = self.list_trades()

        # Patterns
        ts_re = re.compile(r"^(?P<dt>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(?P<ms>\d{3})")
        built_re = re.compile(
            r"SignalEngine:\s+(?P<sym>[A-Z0-9]+)\s+✅ SIGNAL BUILT -\s+(?P<dir>.+?)\s+\|\s+entry=(?P<entry>[0-9.]+)"
            r"(?:\s+\|\s+RR=(?P<rr>[0-9.]+))?"
            r"(?:\s+\|\s+TP1=(?P<tp1pct>\d+)%.*?)?$"
        )
        found_re = re.compile(
            r"SignalEngine:\s+✅ SIGNAL FOUND -\s+(?P<sym>[A-Z0-9]+)\s+score=(?P<score>[0-9.]+)\s+\(порог=(?P<th>[0-9.]+)\)"
        )

        last_built_by_symbol: Dict[str, Dict[str, Any]] = {}

        added = 0
        skipped = 0
        errors = 0

        p = Path(log_path)
        if not p.exists():
            raise FileNotFoundError(f"Signals log not found: {log_path}")

        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            try:
                m_ts = ts_re.match(line)
                if not m_ts:
                    continue
                dt = datetime.strptime(m_ts.group("dt"), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                if dt < dt_from or dt > dt_to:
                    continue

                m_b = built_re.search(line)
                if m_b:
                    sym = m_b.group("sym")
                    last_built_by_symbol[sym] = {
                        "dt": dt,
                        "direction": (m_b.group("dir") or "").strip(),
                        "entry": float(m_b.group("entry")),
                        "rr": float(m_b.group("rr")) if m_b.group("rr") else None,
                        "tp1_profit_pct": int(m_b.group("tp1pct")) if m_b.group("tp1pct") else None,
                    }
                    continue

                m_f = found_re.search(line)
                if not m_f:
                    continue

                sym = m_f.group("sym")
                built = last_built_by_symbol.get(sym)
                if not built:
                    skipped += 1
                    continue

                direction = str(built.get("direction") or "").strip() or "Unknown"
                entry = float(built.get("entry") or 0.0)
                if entry <= 0:
                    skipped += 1
                    continue

                # Dedupe: same symbol+direction with very close opened_at and entry
                def _exists() -> bool:
                    for t in existing:
                        if t.symbol != sym:
                            continue
                        if t.direction != direction:
                            continue
                        try:
                            opened = _parse_iso(t.opened_at)
                        except Exception:
                            continue
                        if abs((opened - dt).total_seconds()) > 15 * 60:
                            continue
                        if abs(float(t.entry_price) - entry) / entry > 0.002:  # 0.2%
                            continue
                        return True
                    return False

                if _exists():
                    skipped += 1
                    continue

                now_iso = dt.isoformat()
                trade_id = uuid.uuid4().hex[:12]
                ctx: Dict[str, Any] = {
                    "source": "backfill_signals_log",
                    "backfill": {"log_path": str(p), "matched_built_at": built.get("dt").isoformat() if built.get("dt") else None},
                    "score": float(m_f.group("score")),
                    "threshold": float(m_f.group("th")),
                    "tp1_profit_pct": built.get("tp1_profit_pct"),
                    "rr": built.get("rr"),
                    "assumed_leverage": int(assumed_leverage),
                }

                rec = TradeRecord(
                    trade_id=trade_id,
                    created_at=now_iso,
                    opened_at=now_iso,
                    closed_at=None,
                    status="open",
                    symbol=sym,
                    direction=direction,
                    leverage=int(assumed_leverage),
                    entry_price=float(entry),
                    tp1=None,
                    sl=None,
                    last_price=float(entry),
                    last_update_at=None,
                    max_price_seen=float(entry),
                    min_price_seen=float(entry),
                    exit_price=None,
                    pnl_leveraged_pct=0.0,
                    mae_pct=0.0,
                    mfe_pct=0.0,
                    duration_sec=None,
                    fail_reason=None,
                    context=ctx,
                )

                data = self._load()
                trades = data.get("trades") or []
                trades.append(rec.to_dict())
                data["trades"] = trades
                self._save(data)
                existing.append(rec)
                added += 1
            except Exception:
                errors += 1

        logging.info("TradeJournal: backfill_from_signals_log added=%s skipped=%s errors=%s", added, skipped, errors)
        return added, skipped, errors

    def update_trade(self, trade_id: str, patch: Dict[str, Any]) -> None:
        data = self._load()
        trades = data.get("trades") or []
        for t in trades:
            if not isinstance(t, dict):
                continue
            if str(t.get("trade_id")) == trade_id:
                t.update(patch)
                data["trades"] = trades
                self._save(data)
                return

    def iter_open_trades(self) -> List[TradeRecord]:
        return [t for t in self.list_trades() if t.status == "open"]

    def close_trade(self, trade_id: str, *, status: str, exit_price: float, pnl_leveraged_pct: float, fail_reason: Optional[str] = None) -> None:
        now = _utc_now_iso()
        trades = self.list_trades()
        tr = next((x for x in trades if x.trade_id == trade_id), None)
        duration = None
        if tr:
            try:
                duration = int((_parse_iso(now) - _parse_iso(tr.opened_at)).total_seconds())
            except Exception:
                duration = None
        self.update_trade(
            trade_id,
            {
                "status": status,
                "closed_at": now,
                "exit_price": float(exit_price),
                "pnl_leveraged_pct": float(pnl_leveraged_pct),
                "duration_sec": duration,
                "fail_reason": fail_reason,
            },
        )


