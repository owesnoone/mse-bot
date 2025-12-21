# tg/bot.py
from __future__ import annotations
from aiogram import Bot

async def send_text(bot: Bot, chat_id: int, text: str):
    await bot.send_message(chat_id=chat_id, text=text, disable_web_page_preview=True)
