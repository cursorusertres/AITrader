from __future__ import annotations

import os
from dataclasses import dataclass
from typing import List
from pathlib import Path

import yaml
from dotenv import load_dotenv


@dataclass
class AppConfig:
    timezone: str
    drafts_channel: str


@dataclass
class ScheduleConfig:
    slots: List[str]


@dataclass
class MarketsConfig:
    exchanges_priority: List[str]
    pairs_static: List[str]
    altcoins_max_count: int
    alt_min_volume_usdt_24h: float
    alt_min_price_usdt: float


@dataclass
class ChartsConfig:
    theme: str
    renderer: str
    width: int
    height: int
    timeframes: List[str]


@dataclass
class NewsSource:
    name: str
    url: str


@dataclass
class NewsConfig:
    sources: List[NewsSource]


@dataclass
class SignalWatchlistConfig:
    max_pairs: int
    min_volume_24h_usdt: float


@dataclass
class SignalTimeframesConfig:
    primary: str
    confirmations: List[str]


@dataclass
class SignalSchedulingConfig:
    scan_interval_minutes: int
    us_open_times_utc: List[str]


@dataclass
class SignalThresholdsConfig:
    min_rr: float
    min_tp_pct: float
    min_confidence: float


@dataclass
class SignalDataConfig:
    cache_days: int
    news_channel: str
    telegram_keywords: List[str]
    coinalyze_api_key_env: str
    cryptopanic_api_key_env: str


@dataclass
class SignalFeaturesConfig:
    # Secondary modifiers / context (НЕ меняют направление сделки)
    use_macd_bb_modifiers: bool
    use_vwap: bool
    use_fear_greed: bool
    use_liquidations_ws: bool

    # News layer
    news_llm_enabled: bool
    news_llm_top_n: int
    news_use_telegram: bool

    # Trade output
    tp2_enabled: bool


@dataclass
class SignalMarketShockConfig:
    price_change_pct: float
    lookback_minutes: int
    volume_spike_multiplier: float


@dataclass
class SignalsConfig:
    enabled: bool
    base_deposit_usdt: float
    position_pct: float
    leverage: int
    watchlist: SignalWatchlistConfig
    multi_timeframes: SignalTimeframesConfig
    scheduling: SignalSchedulingConfig
    thresholds: SignalThresholdsConfig
    data: SignalDataConfig
    features: SignalFeaturesConfig
    market_shock: SignalMarketShockConfig


@dataclass
class Config:
    app: AppConfig
    schedule: ScheduleConfig
    markets: MarketsConfig
    charts: ChartsConfig
    news: NewsConfig
    signals: SignalsConfig
    bot_token: str


def load_config() -> Config:
    # Resolve multiple candidate locations for .env (robust on Windows/Cyrillic paths)
    file_path = Path(__file__).resolve()
    parent_chain = list(file_path.parents)
    candidates = [p / ".env" for p in parent_chain[:6]]  # try up to 6 levels up
    candidates.insert(0, Path.cwd() / ".env")

    loaded = False
    for p in candidates:
        if p.exists():
            try:
                load_dotenv(dotenv_path=str(p), override=True)
                loaded = True
                dotenv_path = p
                break
            except Exception:
                continue
    if not loaded:
        load_dotenv(override=True)
        dotenv_path = candidates[0]

    with open(os.path.join("src", "config", "config.yaml"), "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)

    app = AppConfig(
        timezone=raw["app"]["timezone"],
        drafts_channel=raw["app"]["drafts_channel"],
    )
    schedule = ScheduleConfig(slots=list(raw["schedule"]["slots"]))
    markets = MarketsConfig(
        exchanges_priority=list(raw["markets"]["exchanges_priority"]),
        pairs_static=list(raw["markets"]["pairs_static"]),
        altcoins_max_count=int(raw["markets"]["altcoins"]["max_count"]),
        alt_min_volume_usdt_24h=float(raw["markets"]["altcoins"]["min_volume_usdt_24h"]),
        alt_min_price_usdt=float(raw["markets"]["altcoins"]["min_price_usdt"]),
    )
    charts = ChartsConfig(
        theme=raw["charts"]["theme"],
        renderer=raw["charts"].get("renderer", "png_plot"),
        width=int(raw["charts"]["width"]),
        height=int(raw["charts"]["height"]),
        timeframes=list(raw["charts"]["timeframes"]),
    )
    news = NewsConfig(
        sources=[NewsSource(**s) for s in raw["news"]["sources"]]
    )
    signals_raw = raw.get("signals", {})
    signals = SignalsConfig(
        enabled=bool(signals_raw.get("enabled", False)),
        base_deposit_usdt=float(signals_raw.get("base_deposit_usdt", 1000)),
        position_pct=float(signals_raw.get("position_pct", 10)),
        leverage=int(signals_raw.get("leverage", 20)),
        watchlist=SignalWatchlistConfig(
            max_pairs=int(signals_raw.get("watchlist", {}).get("max_pairs", 20)),
            min_volume_24h_usdt=float(signals_raw.get("watchlist", {}).get("min_volume_24h_usdt", 5_000_000)),
        ),
        multi_timeframes=SignalTimeframesConfig(
            primary=str(signals_raw.get("multi_timeframes", {}).get("primary", "1h")),
            confirmations=list(signals_raw.get("multi_timeframes", {}).get("confirmations", ["15m", "4h"])),
        ),
        scheduling=SignalSchedulingConfig(
            scan_interval_minutes=int(signals_raw.get("scheduling", {}).get("scan_interval_minutes", 5)),
            us_open_times_utc=list(signals_raw.get("scheduling", {}).get("us_open_times_utc", ["13:30"])),
        ),
        thresholds=SignalThresholdsConfig(
            min_rr=float(signals_raw.get("thresholds", {}).get("min_rr", 1.8)),
            min_tp_pct=float(signals_raw.get("thresholds", {}).get("min_tp_pct", 0.5)),
            min_confidence=float(signals_raw.get("thresholds", {}).get("min_confidence", 60)),
        ),
        data=SignalDataConfig(
            cache_days=int(signals_raw.get("data", {}).get("cache_days", 90)),
            news_channel=str(signals_raw.get("data", {}).get("news_channel", "")),
            telegram_keywords=list(signals_raw.get("data", {}).get("telegram_keywords", [])),
            coinalyze_api_key_env=str(signals_raw.get("data", {}).get("coinalyze_api_key_env", "COINALYZE_API_KEY")),
            cryptopanic_api_key_env=str(signals_raw.get("data", {}).get("cryptopanic_api_key_env", "CRYPTOPANIC_API_KEY")),
        ),
        features=SignalFeaturesConfig(
            use_macd_bb_modifiers=bool(signals_raw.get("features", {}).get("use_macd_bb_modifiers", True)),
            use_vwap=bool(signals_raw.get("features", {}).get("use_vwap", True)),
            use_fear_greed=bool(signals_raw.get("features", {}).get("use_fear_greed", True)),
            use_liquidations_ws=bool(signals_raw.get("features", {}).get("use_liquidations_ws", True)),
            news_llm_enabled=bool(signals_raw.get("features", {}).get("news_llm_enabled", False)),
            news_llm_top_n=int(signals_raw.get("features", {}).get("news_llm_top_n", 12)),
            news_use_telegram=bool(signals_raw.get("features", {}).get("news_use_telegram", True)),
            tp2_enabled=bool(signals_raw.get("features", {}).get("tp2_enabled", True)),
        ),
        market_shock=SignalMarketShockConfig(
            price_change_pct=float(signals_raw.get("market_shock", {}).get("price_change_pct", 3.5)),
            lookback_minutes=int(signals_raw.get("market_shock", {}).get("lookback_minutes", 15)),
            volume_spike_multiplier=float(signals_raw.get("market_shock", {}).get("volume_spike_multiplier", 2.0)),
        ),
    )
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not bot_token:
        # Fallback: parse .env manually (robust against encoding/BOM issues)
        try:
            with open(dotenv_path, "r", encoding="utf-8") as envf:
                for line in envf:
                    line = line.strip().lstrip("\ufeff")  # strip BOM if present
                    if not line or line.startswith("#"):
                        continue
                    if line.startswith("TELEGRAM_BOT_TOKEN="):
                        bot_token = line.split("=", 1)[1].strip().strip('"').strip("'")
                        break
        except Exception:
            pass
    return Config(
        app=app,
        schedule=schedule,
        markets=markets,
        charts=charts,
        news=news,
        signals=signals,
        bot_token=bot_token,
    )


