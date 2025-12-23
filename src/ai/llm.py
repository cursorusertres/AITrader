from __future__ import annotations

import logging
import os
from typing import Optional


class LLMClient:
    """Тонкая обёртка над LLM-провайдерами с graceful fallback.

    Поддержка:
    - OpenAI (env: OPENAI_API_KEY)
    - Anthropic (env: ANTHROPIC_API_KEY)
    - Fallback: возвращает None (используем локальные генераторы)
    """

    def __init__(self) -> None:
        self.provider = os.getenv("LLM_PROVIDER", "").lower().strip()
        self.openai_key = os.getenv("OPENAI_API_KEY", "").strip()
        self.anthropic_key = os.getenv("ANTHROPIC_API_KEY", "").strip()

        self._openai = None
        self._openai_client = None
        self._anthropic = None
        
        logging.info(f"LLMClient: provider={self.provider}, openai_key={'set' if self.openai_key else 'not set'}, anthropic_key={'set' if self.anthropic_key else 'not set'}")

        if self.provider == "openai" and self.openai_key:
            try:
                import openai  # type: ignore
                import httpx

                # Явно передаём прокси в HTTP-клиент для OpenAI SDK
                proxy_url = os.getenv("HTTPS_PROXY") or os.getenv("HTTP_PROXY")
                logging.info(f"LLMClient: proxy_url={proxy_url}")
                
                if proxy_url:
                    # Увеличиваем таймаут для прокси
                    http_client = httpx.Client(proxy=proxy_url, timeout=60.0)
                    self._openai_client = openai.OpenAI(api_key=self.openai_key, http_client=http_client)
                else:
                    self._openai_client = openai.OpenAI(api_key=self.openai_key)
                
                self._openai = openai  # сохраняем модуль для проверки is_available
                logging.info("LLMClient: OpenAI client initialized successfully")
            except Exception as e:
                logging.error(f"LLMClient: Failed to init OpenAI: {e}")
                self._openai = None
                self._openai_client = None
        elif self.provider in ("anthropic", "claude") and self.anthropic_key:
            try:
                import anthropic  # type: ignore

                self._anthropic = anthropic.Anthropic(api_key=self.anthropic_key)
                logging.info("LLMClient: Anthropic client initialized successfully")
            except Exception as e:
                logging.error(f"LLMClient: Failed to init Anthropic: {e}")
                self._anthropic = None
        else:
            logging.warning(f"LLMClient: No valid provider configured (provider={self.provider})")

    def is_available(self) -> bool:
        if self.provider == "openai":
            return self._openai is not None
        if self.provider in ("anthropic", "claude"):
            return self._anthropic is not None
        return False

    def complete(self, system: str, prompt: str, temperature: float = 0.4, model: Optional[str] = None, max_tokens: int = 700) -> Optional[str]:
        """Единая функция генерации. Возвращает текст или None при ошибке/отсутствии провайдера."""
        if not self.is_available():
            logging.warning("LLMClient.complete: No provider available")
            return None
        
        try:
            if self.provider == "openai" and self._openai_client:
                m = model or os.getenv("OPENAI_MODEL", "gpt-4o-mini")
                logging.info(f"LLMClient: calling OpenAI model={m}")
                resp = self._openai_client.chat.completions.create(
                    model=m,
                    messages=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                result = resp.choices[0].message.content
                logging.info(f"LLMClient: OpenAI returned {len(result) if result else 0} chars")
                return result

            if self.provider in ("anthropic", "claude") and self._anthropic:
                m = model or os.getenv("ANTHROPIC_MODEL", "claude-3-haiku-20240307")
                logging.info(f"LLMClient: calling Anthropic model={m}")
                resp = self._anthropic.messages.create(
                    model=m,
                    system=system,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    messages=[{"role": "user", "content": prompt}],
                )
                result = "".join([b.get("text", "") for b in resp.content])
                logging.info(f"LLMClient: Anthropic returned {len(result) if result else 0} chars")
                return result
        except Exception as e:
            logging.error(f"LLMClient.complete error: {type(e).__name__}: {e}")
            return None
        
        return None


