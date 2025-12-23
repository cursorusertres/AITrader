"""
Запуск Telegram-бота для генерации аналитических постов.

Использование:
    python run_bot.py

Убедитесь что:
1. Установлены все зависимости: pip install -r requirements.txt
2. В .env указан TELEGRAM_BOT_TOKEN
3. Настроен config.yaml
"""

from src.bot.main import main
import asyncio

if __name__ == "__main__":
    asyncio.run(main())

