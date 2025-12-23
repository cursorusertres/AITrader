from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import List, Optional, Tuple
from urllib.parse import urlparse, urljoin

import httpx
import feedparser


def normalize_url(url: str, base: str = "") -> str:
    """
    Нормализует URL:
    - Добавляет https:// если нет схемы
    - Убирает лишние параметры трекинга
    - Фиксит относительные пути
    """
    if not url:
        return ""
    
    url = url.strip()
    
    # Фиксим относительные URL
    if url.startswith("//"):
        url = "https:" + url
    elif url.startswith("/"):
        if base:
            url = urljoin(base, url)
        else:
            url = "https://t.me" + url
    elif not url.startswith(("http://", "https://")):
        url = "https://" + url
    
    # Убираем распространённые трекинг-параметры
    tracking_params = ["utm_source", "utm_medium", "utm_campaign", "utm_content", "ref", "source"]
    try:
        parsed = urlparse(url)
        if parsed.query:
            params = parsed.query.split("&")
            clean_params = [p for p in params if not any(t in p.lower() for t in tracking_params)]
            if clean_params:
                url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}?{'&'.join(clean_params)}"
            else:
                url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    except Exception:
        pass
    
    return url


def fetch_telegram_channel_news(channel: str = "crypto_hd", limit: int = 10) -> List[Tuple[str, str, Optional[datetime]]]:
    """
    Парсит новости из публичного preview Telegram канала.
    
    Args:
        channel: username канала (без @)
        limit: максимальное количество новостей
    
    Returns:
        List[(title, link, datetime)] — новости с заголовком, ссылкой и временем
    """
    channel = channel.lstrip("@")
    url = f"https://t.me/s/{channel}"
    
    try:
        # Telegram обычно работает напрямую без прокси
        # Прокси часто вызывает "illegal request line" ошибку
        with httpx.Client(
            timeout=20.0,
            follow_redirects=True,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.5",
            }
        ) as client:
            resp = client.get(url)
            resp.raise_for_status()
            html = resp.text
                
    except Exception as e:
        logging.warning(f"Failed to fetch Telegram channel {channel}: {e}")
        return []
    
    news_items: List[Tuple[str, str, Optional[datetime]]] = []
    
    # Парсим сообщения канала
    # Telegram preview использует div.tgme_widget_message_wrap
    message_pattern = re.compile(
        r'<div class="tgme_widget_message_wrap[^"]*"[^>]*>'
        r'.*?data-post="([^"]+)"'
        r'.*?<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>',
        re.DOTALL
    )
    
    # Альтернативный паттерн для простых текстов
    simple_pattern = re.compile(
        r'data-post="([^"]+)"[^>]*>.*?'
        r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>',
        re.DOTALL
    )
    
    # Паттерн для времени
    time_pattern = re.compile(r'datetime="([^"]+)"')
    
    matches = message_pattern.findall(html) or simple_pattern.findall(html)
    
    if not matches:
        # Fallback: ищем любые посты
        post_pattern = re.compile(
            r'data-post="' + re.escape(channel) + r'/(\d+)".*?'
            r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>',
            re.DOTALL | re.IGNORECASE
        )
        raw_matches = post_pattern.findall(html)
        matches = [(f"{channel}/{m[0]}", m[1]) for m in raw_matches]
    
    for post_id, text_html in matches[-limit*2:]:  # Берём больше, потом фильтруем
        # Чистим HTML от тегов
        text = re.sub(r'<[^>]+>', ' ', text_html)
        text = re.sub(r'\s+', ' ', text).strip()
        
        if len(text) < 20:
            continue
        
        # Берём первые 200 символов как заголовок
        title = text[:200]
        if len(text) > 200:
            # Обрезаем по слову
            last_space = title.rfind(' ')
            if last_space > 100:
                title = title[:last_space] + "..."
            else:
                title = title + "..."
        
        # Формируем ссылку на пост
        if "/" not in post_id:
            post_id = f"{channel}/{post_id}"
        link = f"https://t.me/{post_id}"
        
        # Пытаемся найти время
        post_time = None
        time_match = time_pattern.search(html[html.find(post_id):html.find(post_id)+500] if post_id in html else "")
        if time_match:
            try:
                post_time = datetime.fromisoformat(time_match.group(1).replace("Z", "+00:00"))
            except Exception:
                pass
        
        news_items.append((title, link, post_time))
    
    # Дедупликация и сортировка
    seen_titles = set()
    unique_items: List[Tuple[str, str, Optional[datetime]]] = []
    
    for title, link, dt in reversed(news_items):  # reversed чтобы новые были первыми
        title_key = title[:50].lower()
        if title_key not in seen_titles:
            seen_titles.add(title_key)
            unique_items.append((title, normalize_url(link), dt))
    
    return unique_items[:limit]


def fetch_crypto_hd_news(limit: int = 5) -> List[Tuple[str, str]]:
    """
    Парсит новости из @crypto_hd и других источников.
    Возвращает: List[(title, link)]
    """
    all_news: List[Tuple[str, str]] = []
    
    # 1. Пробуем Telegram канал напрямую (HTML парсинг)
    tg_news = fetch_telegram_channel_news("crypto_hd", limit=limit * 2)
    for title, link, _ in tg_news:
        all_news.append((title, link))
    
    if len(all_news) >= limit:
        return all_news[:limit]
    
    # 2. RSS fallback источники
    fallback_rss = [
        "https://cointelegraph.com/rss",
        "https://cryptopanic.com/news/rss/",
        "https://www.coindesk.com/arc/outboundfeeds/rss/",
    ]
    
    for rss_url in fallback_rss:
        try:
            feed = feedparser.parse(rss_url)
            for entry in feed.entries[:limit]:
                title = entry.get("title", "").strip()
                link = normalize_url(entry.get("link", ""))
                if title and link and len(title) > 10:
                    all_news.append((title, link))
            if len(all_news) >= limit * 2:
                break
        except Exception as e:
            logging.debug(f"RSS fetch failed for {rss_url}: {e}")
            continue
    
    # Дедупликация
    return _deduplicate_news(all_news)[:limit]


def fetch_multi_source_news(
    limit: int = 10,
    channels: List[str] = None,
    rss_urls: List[str] = None
) -> List[Tuple[str, str, str, Optional[datetime]]]:
    """
    Собирает новости из нескольких источников с указанием источника.
    
    Returns:
        List[(title, link, source_name, datetime)]
    """
    if channels is None:
        channels = ["crypto_hd"]
    if rss_urls is None:
        rss_urls = [
            "https://cointelegraph.com/rss",
            "https://cryptopanic.com/news/rss/",
        ]
    
    all_news: List[Tuple[str, str, str, Optional[datetime]]] = []
    
    # Telegram каналы
    for channel in channels:
        items = fetch_telegram_channel_news(channel, limit=limit)
        for title, link, dt in items:
            all_news.append((title, link, f"@{channel}", dt))
    
    # RSS
    for rss_url in rss_urls:
        try:
            feed = feedparser.parse(rss_url)
            source_name = feed.feed.get("title", urlparse(rss_url).netloc)[:20]
            
            for entry in feed.entries[:limit]:
                title = entry.get("title", "").strip()
                link = normalize_url(entry.get("link", ""))
                
                # Парсим время
                dt = None
                if hasattr(entry, "published_parsed") and entry.published_parsed:
                    try:
                        dt = datetime(*entry.published_parsed[:6])
                    except Exception:
                        pass
                
                if title and link:
                    all_news.append((title, link, source_name, dt))
        except Exception as e:
            logging.debug(f"RSS failed {rss_url}: {e}")
    
    # Сортируем по времени (новые первыми)
    def sort_key(item):
        dt = item[3]
        if dt is None:
            return datetime.min
        return dt
    
    all_news.sort(key=sort_key, reverse=True)
    
    # Дедупликация
    seen = set()
    unique: List[Tuple[str, str, str, Optional[datetime]]] = []
    for title, link, source, dt in all_news:
        key = title[:50].lower()
        if key not in seen:
            seen.add(key)
            unique.append((title, link, source, dt))
    
    return unique[:limit]


def _deduplicate_news(news: List[Tuple[str, str]]) -> List[Tuple[str, str]]:
    """Убирает дубликаты по заголовкам."""
    seen = set()
    unique = []
    
    for title, link in news:
        normalized = " ".join(title.lower().split())[:50]
        if normalized not in seen:
            seen.add(normalized)
            unique.append((title, link))
    
    return unique


def filter_relevant_news(
    news: List[Tuple[str, str]], 
    keywords: List[str],
    exclude_keywords: List[str] = None
) -> List[Tuple[str, str]]:
    """
    Фильтрует новости по ключевым словам.
    
    Args:
        news: список (title, link)
        keywords: слова для включения
        exclude_keywords: слова для исключения
    """
    if exclude_keywords is None:
        exclude_keywords = ["sponsored", "advertisement", "partner"]
    
    keywords_lower = [k.lower() for k in keywords]
    exclude_lower = [e.lower() for e in exclude_keywords]
    
    relevant = []
    for title, link in news:
        title_lower = title.lower()
        
        # Проверяем исключения
        if any(ex in title_lower for ex in exclude_lower):
            continue
        
        # Проверяем включения
        if any(kw in title_lower for kw in keywords_lower):
            relevant.append((title, link))
    
    return relevant


def create_news_summary(title: str, link: str) -> dict:
    """
    Создаёт структурированную выжимку новости.
    """
    title_lower = title.lower()
    
    # Определяем тип новости и генерируем релевантный summary
    if any(kw in title_lower for kw in ["surge", "jump", "rise", "rally", "pump", "рост", "взлет"]):
        category = "bullish"
        impact = "позитивно"
    elif any(kw in title_lower for kw in ["fall", "drop", "crash", "dump", "decline", "падение"]):
        category = "bearish"
        impact = "негативно"
    elif any(kw in title_lower for kw in ["sec", "regulation", "law", "ban", "регулятор"]):
        category = "regulation"
        impact = "создаёт неопределённость"
    elif any(kw in title_lower for kw in ["etf", "institutional", "институционал"]):
        category = "institutional"
        impact = "привлекает крупных игроков"
    elif any(kw in title_lower for kw in ["hack", "exploit", "vulnerability", "взлом"]):
        category = "security"
        impact = "вызывает опасения"
    elif any(kw in title_lower for kw in ["partnership", "integration", "launch", "партнёрство"]):
        category = "adoption"
        impact = "расширяет применение"
    else:
        category = "general"
        impact = "формирует настроения"
    
    # Генерируем краткий пересказ
    # Вместо хардкода используем части заголовка
    short_title = title[:80] + "..." if len(title) > 80 else title
    
    return {
        "title": title,
        "short_title": short_title,
        "link": normalize_url(link),
        "category": category,
        "impact": impact,
    }


def format_news_for_text(news_item: dict, style: str = "inline") -> str:
    """
    Форматирует новость для вставки в текст.
    
    Args:
        news_item: результат create_news_summary()
        style: 'inline' — ссылка в тексте, 'block' — отдельный блок
    """
    title = news_item.get("short_title", news_item.get("title", ""))
    link = news_item.get("link", "")
    impact = news_item.get("impact", "")
    
    if style == "inline":
        # Короткая вставка в текст
        # Находим 1-2 ключевых слова для якоря
        words = title.split()
        if len(words) > 3:
            anchor = " ".join(words[1:3])
        else:
            anchor = words[0] if words else "новость"
        
        return f"<a href='{link}'>{anchor}</a> {impact}"
    
    else:  # block
        return f"📰 <a href='{link}'>{title}</a>"
