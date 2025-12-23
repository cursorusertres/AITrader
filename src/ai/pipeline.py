from __future__ import annotations

import json
import logging
from typing import Dict, Optional

from .llm import LLMClient
from src.posting.html_validator import HTMLValidator


# ==================== ЧЕЛОВЕЧНЫЙ СТИЛЬ ====================

DEEP_ANALYSIS_SYSTEM = """Ты — реальный трейдер, который делится мыслями в своём канале. Пиши как живой человек, а не робот.

ТВОЙ СТИЛЬ:
- Пиши от первого лица: "Смотрю на...", "Вижу, что...", "Мне кажется..."
- Размышляй вслух: "Может быть это знак?", "Кто знает...", "Интересно, что..."
- Задавай вопросы читателю: "Что думаете?", "Немного интриги, да?"
- Используй связки: "Кстати,", "К слову,", "Между прочим,", "А вот тут интересно..."
- Добавляй лёгкую иронию: "не так уж плохо для понедельника 😏"
- Эмодзи в контексте размышлений: 🤔 думаю, 😏 ирония, 📊 данные

СТРУКТУРА (но БЕЗ явных заголовков!):
- Начни с наблюдения: "Смотрю на #BTC и вижу..."
- Расскажи что происходит с ценой и уровнями
- Поделись мыслями о Smart Money если есть данные
- Порассуждай о сценариях: "Если пробьём... то может быть..."
- Если есть новости — вплети естественно: "Кстати, наткнулся на <a href='url'>интересную новость</a> о том, что..."
- Заверши личным мнением: "Буду следить", "Посмотрим что будет"

ВАЖНО:
- Используй #BTC, #ETH, #SOL вместо Bitcoin, Ethereum, Solana
- Цифры только из JSON!
- НЕ рекомендуй покупать/продавать
- НЕ используй нумерацию (1. 2. 3.) и буллеты
- Ссылки СТРОГО в формате: <a href='URL'>текст</a> (НЕ >>текст, НЕ [текст](url))
- Пиши слитным текстом, без чётких блоков
- НЕ анализируй стейблкоины (USDC, USDT, DAI) — они всегда стабильны!

ДЛИНА: 1200-2000 символов. Живой разговорный текст!
"""


MARKET_OVERVIEW_SYSTEM = """Ты — трейдер, который делится утренним/дневным обзором рынка в своём канале. Пиши как живой человек.

СТИЛЬ:
- Начни неформально: "Итак, заглянем что у нас сегодня!", "Ну что, смотрим на рынок..."
- Пиши от первого лица с размышлениями
- Используй #BTC, #ETH, #SOL вместо полных названий
- Задавай вопросы: "Интересно, правда?", "Что скажете?"
- Лёгкая ирония уместна: "классика жанра 😏"
- Эмодзи по контексту: 🤔💰📈📉

СТРУКТУРА (естественная, без заголовков):
- Общее впечатление о рынке
- #BTC: цена, уровни, твои мысли
- #ETH: коротко, в сравнении с битком
- Альты если интересны
- Новости вплетай естественно: "Кстати, <a href='url'>пишут</a>, что..."
- Твой взгляд на ситуацию

ЗАПРЕЩЕНО:
- Заголовки типа "BTC анализ:", "Общая картина:"
- Нумерация и буллеты
- Сухой роботизированный стиль
- Рекомендации покупать/продавать

ДЛИНА: 1000-1800 символов.
"""


NEWS_DIGEST_SYSTEM = """Ты — трейдер, который делится новостями в своём стиле.

СТИЛЬ:
- "Кстати, наткнулся на интересное..."
- "Вот что пишут: <a href='url'>ссылка</a>"
- Своё мнение: "Думаю, это может повлиять...", "Не уверен что это важно, но..."
- Эмодзи: 📰💬

ДЛИНА: до 800 символов.
"""


CRITIC_SYSTEM = """Ты редактор. Твоя задача — улучшить текст и ВЕРНУТЬ ТОЛЬКО УЛУЧШЕННЫЙ ТЕКСТ.

Проверь и исправь:
- Если слишком сухой — добавь живости, вопросы, размышления
- Bitcoin → #BTC, Ethereum → #ETH, Solana → #SOL
- Убери заголовки типа "BTC анализ:"
- Убери нумерацию (1. 2. 3.) и буллеты

НЕ ПИШИ оценку или комментарии!
ВЕРНИ ТОЛЬКО ГОТОВЫЙ ТЕКСТ ДЛЯ ПУБЛИКАЦИИ!"""


class AnalysisPipeline:
    """Генерация человечных текстов через LLM."""

    def __init__(self) -> None:
        self.llm = LLMClient()

    def generate(self, facts: Dict, persona_hint: Optional[str] = None) -> Optional[str]:
        if not self.llm.is_available():
            logging.warning("LLM NOT AVAILABLE! Using fallback.")
            return None

        logging.info(f"🤖 LLM generating human-style text...")

        system_prompt = self._select_system_prompt(facts, persona_hint)
        prompt = self._build_rich_prompt(facts)
        
        # Генерация
        draft = self.llm.complete(system_prompt, prompt, temperature=0.8, max_tokens=1200)
        if not draft:
            logging.warning("LLM returned None!")
            return None

        logging.info(f"✅ LLM draft: {len(draft)} chars")
        
        # Критик для улучшения стиля
        critic_prompt = f"""JSON данные:
{json.dumps(facts, ensure_ascii=False)}

Текст для проверки:
{draft}"""
        
        checked = self.llm.complete(CRITIC_SYSTEM, critic_prompt, temperature=0.4, max_tokens=1200)
        text = checked or draft
        result = self._postprocess(text)
        
        logging.info(f"✅ LLM final: {len(result)} chars")
        return result

    def _select_system_prompt(self, facts: Dict, persona_hint: Optional[str]) -> str:
        kind = facts.get("kind", "")
        
        if kind == "market_overview":
            return MARKET_OVERVIEW_SYSTEM
        elif kind == "news_digest":
            return NEWS_DIGEST_SYSTEM
        else:
            return DEEP_ANALYSIS_SYSTEM

    def _build_rich_prompt(self, facts: Dict) -> str:
        """Строит промпт с данными и новостями."""
        
        sections = []
        
        # === BTC ===
        if "btc" in facts:
            btc = facts["btc"]
            btc_text = f"""#BTC:
- Цена: ${btc.get('price', 0):,.0f}
- Изменение: {btc.get('change_24h', 0):+.1f}%
- Диапазон: {btc.get('range', 'N/A')}
- Поддержка: ${btc.get('support', 0):,.0f}
- Сопротивление: ${btc.get('resistance', 0):,.0f}
- Тренд: {btc.get('trend', 'N/A')}"""
            
            if btc.get('smart_money'):
                sm = btc['smart_money']
                btc_text += f"""
- OI: {sm.get('oi_trend', 'stable')}
- Funding: {sm.get('funding_sentiment', 'neutral')}"""
            
            sections.append(btc_text)
        
        # === ETH ===
        if "eth" in facts:
            eth = facts["eth"]
            sections.append(f"""#ETH:
- Цена: ${eth.get('price', 0):,.0f}
- Изменение: {eth.get('change_24h', 0):+.1f}%
- Тренд: {eth.get('trend', 'N/A')}""")
        
        # === Отдельная монета ===
        if "price" in facts and "symbol" in facts:
            symbol = facts["symbol"].replace("USDT", "")
            p = facts["price"]
            sections.append(f"""#{symbol}:
- Цена: ${p.get('current', 0):,.4f}
- Изменение 6ч: {p.get('change_4h', p.get('change_24h', 0)):+.1f}%
- High: ${p.get('high_24h', 0):,.4f}
- Low: ${p.get('low_24h', 0):,.4f}""")
        
        if "structure" in facts:
            s = facts["structure"]
            sections.append(f"""Уровни:
- Поддержка: ${s.get('support', 0):,.4f}
- Сопротивление: ${s.get('resistance', 0):,.4f}""")
        
        if "smart_money" in facts:
            sm = facts["smart_money"]
            sections.append(f"""Smart Money:
- OI: {sm.get('oi_trend', 'stable')} ({sm.get('oi_change', 0):+.1f}%)
- Funding: {sm.get('funding_sentiment', 'neutral')}
- L/S: {sm.get('ls_ratio', 1):.2f}""")
        
        # === MTF ===
        if "mtf" in facts:
            mtf = facts["mtf"]
            tf_info = []
            if mtf.get('timeframes'):
                for tf, data in mtf['timeframes'].items():
                    tf_info.append(f"{tf}: RSI {data.get('rsi', 50):.0f}")
            sections.append(f"MTF: {mtf.get('consensus', 'mixed')} | " + ", ".join(tf_info[:3]))
        
        # === Наблюдения ===
        if facts.get("observations"):
            sections.append("Наблюдения:\n" + "\n".join(f"- {o}" for o in facts["observations"][:4]))
        
        # === Сценарии ===
        if facts.get("scenarios"):
            sc = facts["scenarios"]
            sc_text = "Сценарии:"
            if sc.get("bullish"):
                sc_text += f"\n- Рост: {sc['bullish']}"
            if sc.get("bearish"):
                sc_text += f"\n- Падение: {sc['bearish']}"
            sections.append(sc_text)
        
        # === Альты ===
        if facts.get("alts"):
            alts_text = "Альты:\n" + "\n".join(
                f"- #{a['symbol'].replace('USDT', '')}: {a.get('change_24h', 0):+.1f}%"
                for a in facts["alts"][:3]
            )
            sections.append(alts_text)
        
        # === НОВОСТИ (важно для ссылок) ===
        if facts.get("news"):
            news_text = "НОВОСТИ (вставь в текст со ссылками!):\n"
            for n in facts["news"][:3]:
                title = n.get('title', '')[:60]
                link = n.get('link', '')
                if link:
                    news_text += f"- {title}... → {link}\n"
            sections.append(news_text)
        
        data_block = "\n\n".join(sections)
        
        prompt = f"""=== ДАННЫЕ ===

{data_block}

=== ЗАДАНИЕ ===

Напиши пост в ЖИВОМ стиле настоящего трейдера:
- Начни с "Смотрю на..." или "Ну что, глянем..."
- Размышляй вслух, задавай вопросы
- Если есть новости — вставь ссылку в текст: <a href='URL'>пишут</a> или <a href='URL'>интересная новость</a>
- Используй #BTC, #ETH, не Bitcoin, Ethereum
- Добавь немного иронии и эмодзи 🤔😏

Цифры ТОЛЬКО из данных выше!"""

        return prompt

    def _postprocess(self, text: str) -> str:
        import re
        out = text
        
        # 0) Конвертация markdown в HTML
        # [текст](url) -> <a href='url'>текст</a>
        out = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r"<a href='\2'>\1</a>", out)
        # **текст** -> <b>текст</b>
        out = re.sub(r'\*\*([^*]+)\*\*', r'<b>\1</b>', out)
        # *текст* -> <i>текст</i>
        out = re.sub(r'(?<!\*)\*([^*]+)\*(?!\*)', r'<i>\1</i>', out)
        # ### Заголовок -> <b>Заголовок</b>
        out = re.sub(r'^#{1,3}\s*(.+)$', r'<b>\1</b>', out, flags=re.MULTILINE)
        
        # 1) Убрать нумерацию
        out = re.sub(r'^\d+\.\s+', '', out, flags=re.MULTILINE)
        
        # 2) Заменить полные названия на хештеги
        replacements = [
            (r'\bBitcoin\b', '#BTC'),
            (r'\bЛЫЩУШШ\b', '#BTC'),
            (r'\bЛшесщшт\b', '#BTC'),
            (r'\bEthereum\b', '#ETH'),
            (r'\bSolana\b', '#SOL'),
            (r'\bRipple\b', '#XRP'),
            (r'\bБиткоин[ае|у|ом]?\b', '#BTC'),
            (r'\bЭфириум[ае|у|ом]?\b', '#ETH'),
            (r'\bбиткоин[аеу|ом]?\b', '#BTC'),
            (r'\bэфириум[ау|ом]?\b', '#ETH'),
            (r'\bэфир[ау|ом]?\b', '#ETH'),
        ]
        for pattern, repl in replacements:
            out = re.sub(pattern, repl, out, flags=re.IGNORECASE)
        
        # 3) Удалить мусорные хештеги
        garbage_tags = [
            r'#[Кк]рипто[Аа]нализ', r'#[Кк]рипта', r'#[Тт]рейдинг',
            r'#[Кк]риптовалют[аы]?', r'#[Аа]нализ', r'#Аналитика',
        ]
        for tag in garbage_tags:
            out = re.sub(tag + r'\s*', '', out)
        
        # 4) Убрать явные заголовки типа "BTC анализ:" или "Общая картина:"
        out = re.sub(r'^[A-ZА-Я#][^:]*:\s*$', '', out, flags=re.MULTILINE)
        
        # 5) Убрать буллеты
        out = re.sub(r'^[\s]*[•\-\*]\s+', '', out, flags=re.MULTILINE)
        
        # 6) Убрать лишние пустые строки
        out = re.sub(r'\n{3,}', '\n\n', out)
        
        # 7) Удалить дубли строк
        lines = [l.strip() for l in out.split("\n") if l.strip()]
        dedup = []
        for l in lines:
            if not dedup or dedup[-1] != l:
                dedup.append(l)
        out = "\n\n".join(dedup)
        
        # 8) Лёгкая обрезка если совсем длинный
        if len(out) > 3500:
            out = out[:3500]
            last_period = max(out.rfind('. '), out.rfind('.\n'), out.rfind('!'), out.rfind('?'))
            if last_period > 2500:
                out = out[:last_period + 1]
        
        # 9) Исправить ссылки
        # LLM иногда генерирует >>текст или > >текст
        out = re.sub(r'>>\s*', '>', out)  # >> -> >
        out = re.sub(r'>\s+>', '>', out)  # > > -> >
        # Унифицируем кавычки href
        out = re.sub(r'<a href="([^"]+)">', r"<a href='\1'>", out)
        # Если LLM написал href='url'>>text — убираем лишний >
        out = re.sub(r"href='([^']+)'>>", r"href='\1'>", out)
        
        # 10) Убрать <b> вокруг целых абзацев (оставить только для коротких фраз)
        def fix_bold(match):
            content = match.group(1)
            # Если контент длинный (>100 символов) — убираем <b>
            if len(content) > 100:
                return content
            return f'<b>{content}</b>'
        out = re.sub(r'<b>([^<]+)</b>', fix_bold, out)
        
        # 11) Валидация HTML
        out = HTMLValidator.validate_and_fix(out)
        
        return out.strip()
