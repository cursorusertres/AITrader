from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone, timedelta
from typing import List, Sequence, Optional, Dict, Tuple

import httpx
from bs4 import BeautifulSoup
import feedparser
import os

from .cryptopanic_api import CryptoPanicAPIClient
from .news_llm import NewsLLMClassifier
from .models import NewsPulse, NewsAnalysis


#
# NOTE:
# NewsPulse/NewsAnalysis moved to src.trading.watchers.models to avoid circular imports.
#


class TelegramNewsWatcher:
    """
    Парсит публичную web-версию Telegram-канала и выделяет новости с ключевыми словами.
    """

    def __init__(
        self,
        channel: str,
        keywords: Sequence[str],
        *,
        request_timeout: float = 10.0,
    ) -> None:
        self.channel = channel.lstrip("@")
        self.keywords = [k.lower() for k in keywords if k]
        self._client = httpx.AsyncClient(timeout=request_timeout, headers={"User-Agent": "Mozilla/5.0"})

    async def close(self) -> None:
        await self._client.aclose()

    async def fetch_recent(self, limit: int = 20) -> List[NewsPulse]:
        if not self.keywords:
            return []
        url = f"https://t.me/s/{self.channel}"
        try:
            resp = await self._client.get(url)
            resp.raise_for_status()
        except Exception as exc:
            logging.warning("NewsWatcher: failed to fetch channel %s: %s", self.channel, exc)
            return []

        soup = BeautifulSoup(resp.text, "html.parser")
        nodes = soup.select(".tgme_widget_message")[-limit:]
        pulses: List[NewsPulse] = []

        for node in nodes:
            text_el = node.select_one(".tgme_widget_message_text")
            if not text_el:
                continue
            text = text_el.get_text(" ", strip=True)
            lower = text.lower()
            if not any(keyword in lower for keyword in self.keywords):
                continue
            time_el = node.select_one("time")
            if time_el and time_el.has_attr("datetime"):
                try:
                    timestamp = datetime.fromisoformat(time_el["datetime"])
                except ValueError:
                    timestamp = datetime.now(timezone.utc)
            else:
                timestamp = datetime.now(timezone.utc)

            symbols = self._extract_symbols(lower)
            importance = 1 + sum(lower.count(keyword) for keyword in self.keywords)
            sentiment, category = self._analyze_sentiment(text)
            
            pulses.append(NewsPulse(
                timestamp=timestamp, 
                text=text, 
                importance=min(importance, 5), 
                symbols=symbols,
                source=f"@{self.channel}",
                sentiment=sentiment,
                category=category,
            ))

        return pulses

    @staticmethod
    def _extract_symbols(text: str) -> List[str]:
        """Извлекает упомянутые криптовалютные символы."""
        # Известные символы
        known_symbols = {
            "BTC", "ETH", "SOL", "XRP", "DOGE", "ADA", "BNB", "AVAX", "LINK", "DOT",
            "LTC", "MATIC", "UNI", "ATOM", "NEAR", "APT", "AAVE", "OP", "ARB", "SUI",
            "TON", "TRX", "SHIB", "ICP", "FIL", "ETC", "IMX", "INJ", "MKR", "GRT",
            "FTM", "RNDR", "ALGO", "FLOW", "EOS", "XTZ", "SAND", "MANA", "AXS", "QNT",
            "SNX", "CHZ", "MINA", "NEO", "CRV", "ZIL", "APE", "ENA", "GALA", "WOO",
            "EGLD", "STX", "KAVA", "CFX", "CAKE", "GMX", "PERP", "DYDX", "COMP", "1INCH",
            "LRC", "ENJ", "BAT", "YFI", "ZEC", "DASH", "IOTA", "WAVES", "KSM", "ANKR",
            "SKL", "SUSHI", "CELO", "BAND", "STORJ", "ONT", "OCEAN", "REN", "KNC", "BAL",
            "UMA", "RUNE", "LDO", "SEI", "TIA", "JUP", "WLD", "PENDLE", "JTO", "W",
            "BLUR", "ORDI", "FET", "AGIX", "AI", "BITCOIN", "ETHEREUM", "SOLANA"
        }
        
        tokens = set()
        for token in text.upper().split():
            clean = token.strip("#$@.,!?()[]{}").replace("USDT", "").replace("USD", "")
            if clean in known_symbols:
                tokens.add(clean)
        
        # Также ищем полные названия
        text_upper = text.upper()
        if "BITCOIN" in text_upper:
            tokens.add("BTC")
        if "ETHEREUM" in text_upper:
            tokens.add("ETH")
        if "SOLANA" in text_upper:
            tokens.add("SOL")
        if "RIPPLE" in text_upper:
            tokens.add("XRP")
        if "DOGECOIN" in text_upper:
            tokens.add("DOGE")
        
        return list(tokens)

    @staticmethod
    def _analyze_sentiment(text: str) -> Tuple[str, str]:
        """Анализирует тональность и категорию новости."""
        lower = text.lower()
        
        # Категории
        category = "general"
        if any(kw in lower for kw in ["sec", "регулятор", "regulation", "lawsuit", "суд", "compliance"]):
            category = "regulation"
        elif any(kw in lower for kw in ["etf", "institutional", "институционал", "grayscale", "blackrock", "fidelity"]):
            category = "institutional"
        elif any(kw in lower for kw in ["hack", "exploit", "vulnerability", "взлом", "атака", "stolen"]):
            category = "hack"
        elif any(kw in lower for kw in ["listing", "листинг", "binance list", "coinbase list"]):
            category = "listing"
        elif any(kw in lower for kw in ["partnership", "партнерство", "integration", "интеграция", "launch"]):
            category = "partnership"
        elif any(kw in lower for kw in ["halving", "халвинг", "upgrade", "обновление", "fork"]):
            category = "technical"
        
        # Тональность
        bullish_words = [
            "surge", "jump", "rise", "rally", "pump", "soar", "breakout", "moon",
            "рост", "взлет", "прорыв", "памп", "bullish", "бычий", "all-time high", "ath",
            "approved", "одобрен", "launch", "запуск", "partnership", "партнерство",
            "adoption", "принятие", "integration", "интеграция", "buy", "покупать"
        ]
        
        bearish_words = [
            "fall", "drop", "crash", "dump", "decline", "plunge", "tank", "collapse",
            "падение", "обвал", "дамп", "bearish", "медвежий", "sell-off", "продажа",
            "hack", "взлом", "exploit", "lawsuit", "иск", "ban", "запрет", "reject",
            "reject", "отклонен", "delay", "задержка", "fear", "страх", "fud"
        ]
        
        bullish_score = sum(1 for w in bullish_words if w in lower)
        bearish_score = sum(1 for w in bearish_words if w in lower)
        
        if bullish_score > bearish_score + 1:
            sentiment = "bullish"
        elif bearish_score > bullish_score + 1:
            sentiment = "bearish"
        else:
            sentiment = "neutral"
        
        return sentiment, category


class NewsWatcher:
    """
    Агрегатор новостей из нескольких источников:
    - Telegram каналы (crypto_hd и другие)
    - RSS фиды (CoinTelegraph, CoinDesk, CryptoPanic)
    - Twitter/X API (опционально)
    
    Выполняет анализ тональности и важности новостей.
    """
    
    # RSS источники по умолчанию
    DEFAULT_RSS_SOURCES = [
        ("CoinTelegraph", "https://cointelegraph.com/rss"),
        ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
        ("CryptoSlate", "https://cryptoslate.com/feed/"),
    ]
    
    # Telegram каналы по умолчанию
    DEFAULT_CHANNELS = ["crypto_hd", "CryptoNewsHerald"]
    
    # Ключевые слова для фильтрации
    DEFAULT_KEYWORDS = [
        # Крипто-специфичные
        "bitcoin", "btc", "ethereum", "eth", "crypto", "blockchain",
        # Важные события
        "sec", "etf", "halving", "regulation", "institutional",
        # Сигнальные слова
        "pump", "dump", "listing", "hack", "exploit", "surge", "crash",
        "breakout", "rally", "sell-off", "all-time high", "ath",
        # Биржи
        "binance", "coinbase", "bybit", "okx", "kraken",
    ]

    def __init__(
        self,
        config=None,  # Config объект
        check_interval_sec: int = 60,
        telegram_channels: List[str] = None,
        rss_sources: List[Tuple[str, str]] = None,
        keywords: List[str] = None,
    ) -> None:
        self.check_interval = check_interval_sec
        self.channels = telegram_channels or self.DEFAULT_CHANNELS
        self.rss_sources = rss_sources or self.DEFAULT_RSS_SOURCES
        self.keywords = [k.lower() for k in (keywords or self.DEFAULT_KEYWORDS)]
        
        # Если есть конфиг, используем настройки из него
        self._use_telegram = True
        self._cryptopanic_api_key = ""
        self._cryptopanic_client: CryptoPanicAPIClient | None = None
        self._news_llm_enabled = False
        self._news_llm_top_n = 0
        self._news_llm: NewsLLMClassifier | None = None
        if config:
            if hasattr(config, 'signals') and hasattr(config.signals, 'data'):
                if config.signals.data.news_channel:
                    channel = config.signals.data.news_channel.lstrip("@")
                    if channel not in self.channels:
                        self.channels.insert(0, channel)
                if config.signals.data.telegram_keywords:
                    self.keywords.extend([k.lower() for k in config.signals.data.telegram_keywords])
                # feature flags
                if hasattr(config.signals, "features"):
                    self._use_telegram = bool(config.signals.features.news_use_telegram)
                    self._news_llm_enabled = bool(config.signals.features.news_llm_enabled)
                    self._news_llm_top_n = int(config.signals.features.news_llm_top_n)

                # CryptoPanic API key (primary)
                env_name = getattr(config.signals.data, "cryptopanic_api_key_env", "CRYPTOPANIC_API_KEY")
                self._cryptopanic_api_key = os.getenv(env_name, "").strip()
                if self._cryptopanic_api_key:
                    self._cryptopanic_client = CryptoPanicAPIClient(self._cryptopanic_api_key)

        if self._news_llm_enabled:
            try:
                self._news_llm = NewsLLMClassifier()
            except Exception as e:
                logging.warning(f"NewsWatcher: failed to init NewsLLMClassifier: {e}")
                self._news_llm = None
        
        self._client = httpx.AsyncClient(
            timeout=15.0, 
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            follow_redirects=True,  # CoinDesk часто отдаёт 308/301, иначе RSS теряется
        )
        self._cache: List[NewsPulse] = []
        self._last_fetch: Optional[datetime] = None

    async def close(self) -> None:
        await self._client.aclose()
        if self._cryptopanic_client:
            await self._cryptopanic_client.close()

    async def get_recent_pulses(self, max_age_minutes: int = 120, limit: int = 30) -> List[NewsPulse]:
        """
        Получает свежие новостные импульсы.
        
        Args:
            max_age_minutes: Максимальный возраст новости в минутах
            limit: Максимальное количество новостей
        
        Returns:
            Список NewsPulse отсортированный по важности
        """
        # Проверяем кеш
        now = datetime.now(timezone.utc)
        if self._last_fetch and (now - self._last_fetch).total_seconds() < 30:
            # Возвращаем кеш если прошло меньше 30 секунд
            return self._filter_by_age(self._cache, max_age_minutes)[:limit]
        
        logging.info("📰 NewsWatcher: загрузка новостей из всех источников...")
        
        all_pulses: List[NewsPulse] = []

        # 1) CryptoPanic API (primary)
        cryptopanic_ok = False
        if self._cryptopanic_client:
            try:
                api_pulses = await self._cryptopanic_client.fetch_latest(limit=limit)
                if api_pulses:
                    all_pulses.extend(api_pulses)
                    cryptopanic_ok = True
                    logging.info(f"📰 NewsWatcher: CryptoPanic API OK ({len(api_pulses)} items)")
            except Exception as e:
                logging.debug(f"CryptoPanic API error: {e}")

        # 2) Telegram (опционально — как дополнительный источник)
        if self._use_telegram:
            tg_tasks = [self._fetch_telegram_channel(ch) for ch in self.channels]
            tg_results = await asyncio.gather(*tg_tasks, return_exceptions=True)
            for result in tg_results:
                if isinstance(result, list):
                    all_pulses.extend(result)
                elif isinstance(result, Exception):
                    logging.debug(f"Telegram fetch error: {result}")

        # 3) RSS (fallback только если API недоступен)
        if not cryptopanic_ok:
            rss_tasks = [self._fetch_rss(name, url) for name, url in self.rss_sources]
            rss_results = await asyncio.gather(*rss_tasks, return_exceptions=True)
            for result in rss_results:
                if isinstance(result, list):
                    all_pulses.extend(result)
                elif isinstance(result, Exception):
                    logging.debug(f"RSS fetch error: {result}")
        
        # 3. Фильтруем и сортируем
        filtered = self._filter_by_age(all_pulses, max_age_minutes)
        filtered = self._deduplicate(filtered)
        filtered.sort(key=lambda p: (p.importance, p.timestamp), reverse=True)

        # 4) LLM classification for top-N only (cached). Fallback stays as-is.
        if self._news_llm and self._news_llm.is_available():
            top_n = max(0, min(len(filtered), self._news_llm_top_n or 0))
            if top_n > 0:
                for p in filtered[:top_n]:
                    try:
                        res = self._news_llm.classify(
                            source=p.source,
                            url=p.url,
                            text=p.text,
                            symbols=p.symbols,
                        )
                        if not res:
                            continue
                        p.category = res["category"]
                        p.sentiment = res["direction"]
                        p.scope = res["scope"]
                        p.severity = int(res["severity"])
                        p.summary = res["summary"]
                        # Severity -> importance (1..5)
                        p.importance = max(p.importance, min(5, 1 + int(p.severity // 20)))
                        p.raw["llm"] = res
                    except Exception:
                        continue
        
        # Обновляем кеш
        self._cache = filtered
        self._last_fetch = now
        
        logging.info(f"📰 NewsWatcher: загружено {len(filtered)} релевантных новостей")
        
        return filtered[:limit]

    async def analyze_news_impact(self, symbol: str = None) -> NewsAnalysis:
        """
        Анализирует влияние новостей на рынок или конкретный символ.
        
        Returns:
            NewsAnalysis с общим настроением и ключевыми событиями
        """
        pulses = await self.get_recent_pulses(max_age_minutes=60, limit=50)
        
        if not pulses:
            return NewsAnalysis(
                overall_sentiment="neutral",
                sentiment_score=0.0,
                key_events=[],
                affected_symbols={},
                summary="Нет значимых новостей за последний час."
            )
        
        # Фильтруем по символу если указан
        if symbol:
            symbol_clean = symbol.replace("USDT", "").replace("USD", "").upper()
            relevant_pulses = [p for p in pulses if symbol_clean in p.symbols or not p.symbols]
        else:
            relevant_pulses = pulses
        
        # Считаем общий sentiment
        bullish_score = sum(1 for p in relevant_pulses if p.sentiment == "bullish") * 2
        bearish_score = sum(1 for p in relevant_pulses if p.sentiment == "bearish") * 2
        
        # Учитываем важность
        for p in relevant_pulses:
            if p.sentiment == "bullish":
                bullish_score += p.importance
            elif p.sentiment == "bearish":
                bearish_score += p.importance
        
        total_score = bullish_score + bearish_score
        if total_score > 0:
            sentiment_score = ((bullish_score - bearish_score) / total_score) * 100
        else:
            sentiment_score = 0.0
        
        # Определяем общий sentiment
        if sentiment_score > 30:
            overall_sentiment = "bullish"
        elif sentiment_score < -30:
            overall_sentiment = "bearish"
        else:
            overall_sentiment = "neutral"
        
        # Собираем affected symbols
        affected_symbols: Dict[str, str] = {}
        for p in relevant_pulses:
            for sym in p.symbols:
                if sym not in affected_symbols:
                    affected_symbols[sym] = p.sentiment
        
        # Ключевые события (топ-5 по важности)
        key_events = sorted(relevant_pulses, key=lambda p: p.importance, reverse=True)[:5]
        
        # Формируем summary
        if key_events:
            top_event = key_events[0]
            summary = f"{top_event.category.upper()}: {top_event.text[:100]}..."
        else:
            summary = "Нет значимых событий."
        
        return NewsAnalysis(
            overall_sentiment=overall_sentiment,
            sentiment_score=sentiment_score,
            key_events=key_events,
            affected_symbols=affected_symbols,
            summary=summary,
        )

    async def _fetch_telegram_channel(self, channel: str) -> List[NewsPulse]:
        """Парсит Telegram канал."""
        channel = channel.lstrip("@")
        url = f"https://t.me/s/{channel}"
        
        try:
            resp = await self._client.get(url)
            resp.raise_for_status()
        except Exception as e:
            logging.debug(f"Telegram channel {channel} fetch failed: {e}")
            return []
        
        soup = BeautifulSoup(resp.text, "html.parser")
        nodes = soup.select(".tgme_widget_message")[-30:]  # Последние 30 сообщений
        pulses: List[NewsPulse] = []
        
        for node in nodes:
            text_el = node.select_one(".tgme_widget_message_text")
            if not text_el:
                continue
            
            text = text_el.get_text(" ", strip=True)
            lower = text.lower()
            
            # Фильтруем по ключевым словам
            if not any(kw in lower for kw in self.keywords):
                continue
            
            # Парсим время
            time_el = node.select_one("time")
            if time_el and time_el.has_attr("datetime"):
                try:
                    timestamp = datetime.fromisoformat(time_el["datetime"].replace("Z", "+00:00"))
                except ValueError:
                    timestamp = datetime.now(timezone.utc)
            else:
                timestamp = datetime.now(timezone.utc)
            
            # Анализируем
            symbols = TelegramNewsWatcher._extract_symbols(lower)
            sentiment, category = TelegramNewsWatcher._analyze_sentiment(text)
            importance = self._calculate_importance(text, category, symbols)
            
            pulses.append(NewsPulse(
                timestamp=timestamp,
                text=text[:500],  # Обрезаем длинные тексты
                importance=importance,
                symbols=symbols,
                source=f"@{channel}",
                sentiment=sentiment,
                category=category,
            ))
        
        logging.debug(f"Telegram @{channel}: найдено {len(pulses)} релевантных новостей")
        return pulses

    async def _fetch_rss(self, source_name: str, url: str) -> List[NewsPulse]:
        """Парсит RSS фид."""
        try:
            resp = await self._client.get(url)
            resp.raise_for_status()
            feed = feedparser.parse(resp.text)
        except Exception as e:
            logging.debug(f"RSS {source_name} fetch failed: {e}")
            return []
        
        pulses: List[NewsPulse] = []
        
        for entry in feed.entries[:20]:  # Последние 20 записей
            title = entry.get("title", "").strip()
            description = entry.get("description", entry.get("summary", "")).strip()
            text = f"{title}. {description}"
            lower = text.lower()
            
            # Фильтруем по ключевым словам
            if not any(kw in lower for kw in self.keywords):
                continue
            
            # Парсим время
            timestamp = datetime.now(timezone.utc)
            if hasattr(entry, "published_parsed") and entry.published_parsed:
                try:
                    timestamp = datetime(*entry.published_parsed[:6], tzinfo=timezone.utc)
                except Exception:
                    pass
            
            # Анализируем
            symbols = TelegramNewsWatcher._extract_symbols(lower)
            sentiment, category = TelegramNewsWatcher._analyze_sentiment(text)
            importance = self._calculate_importance(text, category, symbols)
            
            pulses.append(NewsPulse(
                timestamp=timestamp,
                text=text[:500],
                importance=importance,
                symbols=symbols,
                source=source_name,
                sentiment=sentiment,
                category=category,
            ))
        
        logging.debug(f"RSS {source_name}: найдено {len(pulses)} релевантных новостей")
        return pulses

    def _calculate_importance(self, text: str, category: str, symbols: List[str]) -> int:
        """Рассчитывает важность новости от 1 до 5."""
        importance = 1
        lower = text.lower()
        
        # Категория влияет на важность
        if category in ["regulation", "institutional", "hack"]:
            importance += 2
        elif category in ["listing", "partnership"]:
            importance += 1
        
        # Упоминание крупных монет
        major_coins = {"BTC", "ETH", "SOL", "XRP", "BNB"}
        if any(coin in symbols for coin in major_coins):
            importance += 1
        
        # Сигнальные слова высокой важности
        high_importance_words = [
            "breaking", "срочно", "urgent", "flash", 
            "sec approved", "sec rejected", "etf", "halving",
            "hack", "exploit", "million", "billion",
            "all-time high", "ath", "crash", "collapse"
        ]
        if any(w in lower for w in high_importance_words):
            importance += 1
        
        return min(importance, 5)

    def _filter_by_age(self, pulses: List[NewsPulse], max_age_minutes: int) -> List[NewsPulse]:
        """Фильтрует новости по возрасту."""
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=max_age_minutes)
        return [p for p in pulses if p.timestamp >= cutoff]

    def _deduplicate(self, pulses: List[NewsPulse]) -> List[NewsPulse]:
        """Удаляет дубликаты по похожести текста."""
        seen: set = set()
        unique: List[NewsPulse] = []
        
        for p in pulses:
            # Нормализуем текст для сравнения
            key = " ".join(p.text.lower().split()[:10])
            if key not in seen:
                seen.add(key)
                unique.append(p)
        
        return unique

