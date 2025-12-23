from __future__ import annotations

from aiogram import Bot


async def send_photo_with_caption(bot: Bot, chat_id: str, photo_path: str, caption_html: str) -> None:
    with open(photo_path, "rb") as f:
        await bot.send_photo(chat_id=chat_id, photo=f, caption=caption_html, parse_mode="HTML")


