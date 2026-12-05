"""Messaging helpers with Telegram error handling."""
from __future__ import annotations

import asyncio
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardMarkup

logger = logging.getLogger(__name__)


async def safe_send(
    bot: Bot, chat_id: int, text: str, reply_markup: InlineKeyboardMarkup | None = None
) -> bool:
    for _ in range(2):
        try:
            await bot.send_message(chat_id, text, reply_markup=reply_markup)
            return True
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after + 1)
        except TelegramForbiddenError:
            logger.info("User %s blocked the bot", chat_id)
            return False
        except Exception:
            logger.exception("Failed to send message to %s", chat_id)
            return False
    return False


async def notify_admins(
    bot: Bot, admin_ids: frozenset[int], text: str, reply_markup: InlineKeyboardMarkup | None = None
) -> None:
    for admin_id in admin_ids:
        await safe_send(bot, admin_id, text, reply_markup)
