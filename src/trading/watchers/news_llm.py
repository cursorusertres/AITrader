from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, Optional

from src.ai.llm import LLMClient


NEWS_LLM_SYSTEM = """You classify crypto news events. Return ONLY valid JSON.

You must output a single JSON object with these fields:
- category: one of ["hack","regulation","exchange","ETF","macro","protocol","other"]
- direction: one of ["bullish","bearish","neutral"]
- scope: one of ["market-wide","asset-specific"]
- severity: integer 0..100 (impact magnitude / urgency)
- summary: 1-2 short sentences (English or Russian is ok)

Rules:
- Do NOT propose trades, entries, TP/SL, or long/short.
- Do NOT compute indicators.
- Do NOT include any extra keys.
"""


class NewsLLMClassifier:
    """
    GPT-4o-only classifier for news layer.
    Caches results to disk.
    """

    def __init__(self, *, cache_path: str = "out/cache/news_llm_cache.json") -> None:
        self.llm = LLMClient()
        self.model = "gpt-4o"  # строго по требованию
        self.cache_path = Path(cache_path)
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        try:
            if self.cache_path.exists():
                self._cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except Exception:
            self._cache = {}

    def _save(self) -> None:
        try:
            self.cache_path.write_text(json.dumps(self._cache, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def is_available(self) -> bool:
        # Только OpenAI
        return self.llm.provider == "openai" and self.llm.is_available()

    @staticmethod
    def _key(source: str, url: str, text: str) -> str:
        s = f"{source}|{url}|{text}".encode("utf-8", errors="ignore")
        return hashlib.sha1(s).hexdigest()

    def classify(self, *, source: str, url: str, text: str, symbols: Optional[list[str]] = None) -> Optional[Dict[str, Any]]:
        if not self.is_available():
            return None
        k = self._key(source, url, text)
        if k in self._cache:
            return self._cache[k]

        sym_str = ", ".join(symbols or [])
        prompt = {
            "text": text[:600],
            "url": url,
            "source": source,
            "symbols_hint": sym_str,
        }

        raw = self.llm.complete(
            NEWS_LLM_SYSTEM,
            json.dumps(prompt, ensure_ascii=False),
            temperature=0.2,
            model=self.model,
            max_tokens=220,
        )
        if not raw:
            return None

        # Try to parse JSON
        try:
            data = json.loads(raw)
        except Exception:
            # Sometimes model wraps JSON in text; try to extract the first {...}
            try:
                start = raw.find("{")
                end = raw.rfind("}")
                if start >= 0 and end > start:
                    data = json.loads(raw[start : end + 1])
                else:
                    return None
            except Exception:
                return None

        # Validate / normalize
        try:
            category = str(data["category"])
            direction = str(data["direction"])
            scope = str(data["scope"])
            severity = int(data["severity"])
            summary = str(data["summary"])
        except Exception:
            return None

        allowed_category = {"hack", "regulation", "exchange", "ETF", "macro", "protocol", "other"}
        allowed_direction = {"bullish", "bearish", "neutral"}
        allowed_scope = {"market-wide", "asset-specific"}
        if category not in allowed_category:
            category = "other"
        if direction not in allowed_direction:
            direction = "neutral"
        if scope not in allowed_scope:
            scope = "market-wide"
        severity = max(0, min(100, severity))
        if len(summary) > 260:
            summary = summary[:260].strip()

        result = {
            "category": category,
            "direction": direction,
            "scope": scope,
            "severity": severity,
            "summary": summary,
        }
        self._cache[k] = result
        self._save()
        return result


