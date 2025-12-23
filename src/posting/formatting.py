from __future__ import annotations

from typing import List, Tuple


def build_caption_html(symbol: str, timeframe: str, key_points: List[str], levels: List[str], next_watch: str, news: List[Tuple[str, str]]) -> str:
    lines: List[str] = []
    lines.append(f"<b>{symbol} — ключевые мысли ({timeframe})</b> ⚡️")
    for p in key_points[:2]:
        lines.append(f"— {p}")
    lines.append("")
    if levels:
        lines.append("Уровни:")
        for l in levels:
            lines.append(f"• {l}")
        lines.append("")
    if next_watch:
        lines.append(f"Что смотреть дальше: {next_watch}")
    if news:
        lines.append("")
        lines.append("Новости:")
        for title, url in news[:2]:
            lines.append(f"• <a href=\"{url}\">{title}</a>")
    return "\n".join(lines)


