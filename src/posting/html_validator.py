from __future__ import annotations

import re
import logging
from typing import List, Tuple


class HTMLValidator:
    """Валидатор и исправитель HTML для Telegram."""
    
    # Разрешенные теги Telegram
    ALLOWED_TAGS = ['b', 'i', 'u', 's', 'code', 'pre', 'blockquote', 'a']
    
    @staticmethod
    def validate_and_fix(text: str) -> str:
        """
        Валидирует и исправляет HTML разметку для Telegram.
        
        Исправляет:
        - Незакрытые теги (закрывает в правильном порядке LIFO)
        - Лишние закрывающие теги
        - Неподдерживаемые теги (удаляет)
        - Кривые атрибуты в тегах <a>
        - Пустые теги
        
        Returns:
            Исправленный текст с валидной HTML разметкой
        """
        if not text:
            return text
        
        original_len = len(text)
        
        # 1. Удаляем неподдерживаемые теги (оставляем содержимое)
        text = HTMLValidator._remove_unsupported_tags(text)
        
        # 2. Исправляем теги <a> (нормализуем атрибуты)
        text = HTMLValidator._fix_anchor_tags(text)
        
        # 3. Исправляем порядок и закрытие тегов
        text = HTMLValidator._fix_tag_order(text)
        
        # 4. Удаляем пустые теги
        text = HTMLValidator._remove_empty_tags(text)
        
        # 5. Финальная проверка баланса тегов
        text = HTMLValidator._ensure_tag_balance(text)
        
        if len(text) != original_len:
            logging.info(f"HTML fix: длина изменилась с {original_len} на {len(text)}")
        
        return text
    
    @staticmethod
    def _remove_unsupported_tags(text: str) -> str:
        """Удаляет неподдерживаемые Telegram теги."""
        # Удаляем все теги, кроме разрешенных
        pattern = r'</?(?!b|i|u|s|code|pre|blockquote|a\b)[a-zA-Z][^>]*>'
        return re.sub(pattern, '', text, flags=re.IGNORECASE)
    
    @staticmethod
    def _fix_anchor_tags(text: str) -> str:
        """Нормализует теги <a> - исправляет атрибуты href и удаляет некорректные."""
        # Удаляем теги <a> с пустыми атрибутами или некорректными (например <a href="">, <a =">, <a href=)
        text = re.sub(r'<a\s+[^>]*href\s*=\s*["\']?\s*["\']?\s*>', '', text, flags=re.IGNORECASE)
        text = re.sub(r'<a\s+[^>]*=\s*["\']?\s*["\']?\s*>', '', text, flags=re.IGNORECASE)  # Пустые атрибуты
        text = re.sub(r'<a\s*>', '', text, flags=re.IGNORECASE)  # Тег без атрибутов
        
        # Нормализуем одинарные кавычки в двойные
        text = re.sub(r"<a\s+href=['\"]([^'\"]+)['\"]", r'<a href="\1">', text, flags=re.IGNORECASE)
        # Исправляем кривые форматы href (без кавычек)
        text = re.sub(r'<a\s+href=([^>\s"\'=]+)>', r'<a href="\1">', text, flags=re.IGNORECASE)
        
        # Удаляем теги <a> без href после нормализации
        text = re.sub(r'<a\s+[^>]*>', lambda m: '' if 'href=' not in m.group(0).lower() else m.group(0), text, flags=re.IGNORECASE)
        
        return text
    
    @staticmethod
    def _fix_tag_order(text: str) -> str:
        """
        Исправляет порядок закрытия тегов используя стек (LIFO).
        
        Отслеживает открытые теги и закрывает их в правильном порядке.
        """
        # Паттерны для поиска тегов
        tag_pattern = re.compile(
            r'(<(?P<open>/)?(?P<tag>b|i|u|s|code|pre|blockquote|a)(?:\s+[^>]*)?>|</(?P<close>b|i|u|s|code|pre|blockquote|a)>)',
            re.IGNORECASE
        )
        
        stack: List[Tuple[int, str]] = []  # [(position, tag_name)]
        result_parts: List[str] = []
        last_pos = 0
        
        for match in tag_pattern.finditer(text):
            start, end = match.span()
            is_closing = match.group('open') or match.group('close')
            tag_name = (match.group('tag') or match.group('close') or '').lower()
            
            # Добавляем текст до тега
            if start > last_pos:
                result_parts.append(text[last_pos:start])
            
            if is_closing:
                # Закрывающий тег
                if stack and stack[-1][1] == tag_name:
                    # Правильное закрытие - удаляем из стека
                    stack.pop()
                    result_parts.append(match.group(0))
                else:
                    # Лишний закрывающий тег - пропускаем
                    logging.warning(f"HTML fix: пропущен лишний закрывающий тег </{tag_name}>")
                last_pos = end
            else:
                # Открывающий тег
                if tag_name == 'a':
                    # Проверяем что есть href и он не пустой
                    tag_content = match.group(0)
                    href_match = re.search(r'href\s*=\s*["\']([^"\']+)["\']', tag_content, re.IGNORECASE)
                    if not href_match or not href_match.group(1).strip():
                        # Пропускаем тег <a> без href или с пустым href
                        logging.warning("HTML fix: пропущен тег <a> без href или с пустым href")
                        last_pos = end
                        continue
                
                stack.append((start, tag_name))
                result_parts.append(match.group(0))
                last_pos = end
        
        # Добавляем оставшийся текст
        if last_pos < len(text):
            result_parts.append(text[last_pos:])
        
        # Закрываем все незакрытые теги в обратном порядке (LIFO)
        if stack:
            closing_tags = []
            for _, tag_name in reversed(stack):
                closing_tags.append(f'</{tag_name}>')
            result_parts.extend(closing_tags)
            logging.warning(f"HTML fix: закрыто {len(stack)} тегов в правильном порядке: {[t[1] for t in stack]}")
        
        return ''.join(result_parts)
    
    @staticmethod
    def _remove_empty_tags(text: str) -> str:
        """Удаляет пустые теги."""
        patterns = [
            r'<b></b>', r'<i></i>', r'<u></u>', r'<s></s>',
            r'<code></code>', r'<pre></pre>', r'<blockquote></blockquote>',
            r'<a\s+href="[^"]*"></a>'
        ]
        for pattern in patterns:
            text = re.sub(pattern, '', text, flags=re.IGNORECASE)
        return text
    
    @staticmethod
    def _ensure_tag_balance(text: str) -> str:
        """
        Финальная проверка баланса тегов.
        Используется как последняя страховка.
        """
        # Подсчитываем открывающие и закрывающие теги
        a_open = len(re.findall(r'<a\s+href=', text, re.IGNORECASE))
        a_close = len(re.findall(r'</a>', text, re.IGNORECASE))
        
        if a_open > a_close:
            text += '</a>' * (a_open - a_close)
            logging.warning(f"HTML balance: добавлено {a_open - a_close} закрывающих тегов </a>")
        elif a_close > a_open:
            # Удаляем лишние закрывающие с конца
            for _ in range(a_close - a_open):
                text = re.sub(r'</a>', '', text, count=1, flags=re.IGNORECASE)
            logging.warning(f"HTML balance: удалено {a_close - a_open} лишних </a>")
        
        # Проверяем простые теги
        for tag in ['b', 'i', 'u', 's', 'code', 'pre', 'blockquote']:
            open_count = len(re.findall(f'<{tag}>', text, re.IGNORECASE))
            close_count = len(re.findall(f'</{tag}>', text, re.IGNORECASE))
            
            if open_count > close_count:
                text += f'</{tag}>' * (open_count - close_count)
                logging.warning(f"HTML balance: добавлено {open_count - close_count} закрывающих тегов </{tag}>")
            elif close_count > open_count:
                # Удаляем лишние закрывающие с конца
                for _ in range(close_count - open_count):
                    text = re.sub(f'</{tag}>', '', text, count=1, flags=re.IGNORECASE)
                logging.warning(f"HTML balance: удалено {close_count - open_count} лишних </{tag}>")
        
        return text

