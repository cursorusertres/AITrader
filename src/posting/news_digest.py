from __future__ import annotations

import logging
from datetime import datetime
from typing import Dict, List, Tuple

from src.config import Config
from src.news.telegram_parser import fetch_multi_source_news, create_news_summary, normalize_url
from src.news.rss import fetch_latest_titles
from src.posting.llm_bridge import generate_with_llm
from src.posting.professional_text import generate_news_digest_text


async def generate_news_digest(cfg: Config) -> Dict:
    """
    Генерирует новостной дайджест:
    - Новости из Telegram каналов (@crypto_hd)
    - RSS источники (CoinTelegraph, CryptoPanic, CoinDesk)
    - Категоризация и пересказ
    
    Возвращает: {"text": str, "error": str | None}
    """
    try:
        logging.info("Генерация новостного дайджеста...")
        
        # 1. Получаем новости из всех источников
        rss_urls = [source.url for source in cfg.news.sources]
        
        all_news = fetch_multi_source_news(
            limit=15,
            channels=["crypto_hd"],
            rss_urls=rss_urls
        )
        
        if not all_news:
            return {
                "text": "📰 Не удалось получить новости. Попробуйте позже.",
                "error": "Нет новостей из источников"
            }
        
        # 2. Создаём структурированные новости
        news_items = []
        for title, link, source, dt in all_news[:10]:
            item = create_news_summary(title, link)
            item["source"] = source
            item["datetime"] = dt.isoformat() if dt else None
            news_items.append(item)
        
        # 3. Категоризуем
        categorized = _categorize_news(news_items)
        
        # 4. Пробуем LLM
        facts = {
            "kind": "news_digest",
            "timestamp": datetime.now().isoformat(),
            "news": news_items[:8],
            "categories": {
                cat: len(items) for cat, items in categorized.items() if items
            }
        }
        
        text = generate_with_llm(facts, persona_hint="news_analyst")
        
        if not text:
            # Fallback
            logging.warning("LLM недоступен, используем fallback для дайджеста")
            text = generate_news_digest_text(news_items)
        
        return {
            "text": text,
            "error": None
        }
        
    except Exception as e:
        logging.error(f"Ошибка в generate_news_digest: {e}", exc_info=True)
        return {"text": "", "error": str(e)}


def _categorize_news(news_items: List[dict]) -> Dict[str, List[dict]]:
    """Классифицирует новости по категориям."""
    
    categories = {
        "market": [],      # Рыночные движения
        "regulation": [],  # Регуляции
        "tech": [],        # Технологии
        "adoption": [],    # Принятие
        "security": [],    # Безопасность
        "general": []      # Общие
    }
    
    for item in news_items:
        title = item.get("title", "").lower()
        category = item.get("category", "general")
        
        # Дополнительная классификация по заголовку
        if any(kw in title for kw in ["sec", "regulation", "ban", "law", "court"]):
            category = "regulation"
        elif any(kw in title for kw in ["hack", "exploit", "vulnerability", "security"]):
            category = "security"
        elif any(kw in title for kw in ["price", "surge", "drop", "pump", "rally", "crash"]):
            category = "market"
        elif any(kw in title for kw in ["partnership", "integration", "launch", "adoption"]):
            category = "adoption"
        elif any(kw in title for kw in ["upgrade", "update", "protocol", "network"]):
            category = "tech"
        
        if category in categories:
            categories[category].append(item)
        else:
            categories["general"].append(item)
    
    return categories
