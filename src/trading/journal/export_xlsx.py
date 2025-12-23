from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import pandas as pd

from src.trading.journal.trade_journal import TradeJournal, TradeRecord


def _parse_date(s: str) -> datetime:
    # YYYY-MM-DD
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


def export_trades_xlsx(
    *,
    journal: TradeJournal,
    date_from: str,
    date_to: str,
    output_path: str = "out/exports/trades_export.xlsx",
) -> str:
    """
    Выгрузка сделок в XLSX за период [date_from, date_to].
    Фильтр по opened_at.
    """
    # Fail fast with a clear error if dependency is missing
    import openpyxl  # type: ignore  # noqa: F401
    dt_from = _parse_date(date_from)
    dt_to = _parse_date(date_to)
    dt_to = dt_to.replace(hour=23, minute=59, second=59)

    trades = journal.list_trades()
    rows = []
    for t in trades:
        try:
            opened = datetime.fromisoformat(t.opened_at.replace("Z", "+00:00"))
        except Exception:
            continue
        if opened < dt_from or opened > dt_to:
            continue

        closed_at = t.closed_at or ""
        duration_min = round((t.duration_sec or 0) / 60, 1) if t.duration_sec is not None else ""
        rows.append(
            {
                "date": opened.date().isoformat(),
                "pair": t.symbol,
                "direction": t.direction,
                "leverage": t.leverage,
                "entry_price": t.entry_price,
                "exit_price": t.exit_price if t.exit_price is not None else "",
                "pnl_%": t.pnl_leveraged_pct if t.pnl_leveraged_pct is not None else "",
                "opened_at": t.opened_at,
                "closed_at": closed_at,
                "duration_min": duration_min,
                "status": t.status,
            }
        )

    df = pd.DataFrame(rows)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(out, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name="trades", index=False)
    return str(out)


