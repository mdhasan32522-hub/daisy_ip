"""User registration, ban filter and anti-spam throttling."""
from __future__ import annotations

import logging
import time
from contextlib import suppress
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.filters import BaseFilter
from aiogram.types import CallbackQuery, Message, TelegramObject, User

from bot.config import Config
from bot.db import queries
from bot.db.database import Database
from bot.i18n import t

logger = logging.getLogger(__name__)


class IsAdmin(BaseFilter):
    async def __call__(self, event: Message | CallbackQuery, config: Config) -> bool:
        return event.from_user is not None and event.from_user.id in config.admin_ids


class UserMiddleware(BaseMiddleware):
    """Outer middleware for messages and callback queries.

    - only private chats
    - registers / refreshes the user row
    - silently drops banned users (admins are never banned)
    - throttles non-admins: one update per `rate_limit_seconds`
    - injects `db_user`, `lang`, `is_admin` into handler kwargs
    """

    def __init__(self, db: Database, config: Config) -> None:
        self.db = db
        self.config = config
        self._last: dict[int, float] = {}
        self._warned: set[int] = set()

    def _throttled(self, user_id: int) -> bool:
        now = time.monotonic()
        if now - self._last.get(user_id, 0.0) < self.config.rate_limit_seconds:
            return True
        self._last[user_id] = now
        self._warned.discard(user_id)
        if len(self._last) > 50_000:  # simple memory cap
            cutoff = now - 60
            self._last = {k: v for k, v in self._last.items() if v > cutoff}
        return False

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user: User | None = data.get("event_from_user")
        chat = data.get("event_chat")
        if user is None or user.is_bot:
            return None
        if chat is not None and chat.type != "private":
            return None

        is_admin = user.id in self.config.admin_ids
        db_user = await queries.ensure_user(self.db, user.id, user.username, self.config.default_lang)
        if db_user["is_banned"] and not is_admin:
            if isinstance(event, CallbackQuery):
                with suppress(Exception):
                    await event.answer()
            return None

        lang = db_user["lang"]
        if not is_admin and await queries.is_maintenance(self.db):
            if isinstance(event, CallbackQuery):
                with suppress(Exception):
                    await event.answer(t(lang, "maintenance"), show_alert=True)
            elif isinstance(event, Message):
                with suppress(Exception):
                    await event.answer(t(lang, "maintenance"))
            return None

        if not is_admin and self._throttled(user.id):
            if isinstance(event, CallbackQuery):
                with suppress(Exception):
                    await event.answer(t(lang, "slow_down"))
            elif isinstance(event, Message) and user.id not in self._warned:
                self._warned.add(user.id)
                with suppress(Exception):
                    await event.answer(t(lang, "slow_down"))
            return None

        data["db_user"] = db_user
        data["lang"] = lang
        data["is_admin"] = is_admin
        return await handler(event, data)
