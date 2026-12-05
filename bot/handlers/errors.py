"""Global error handler: log, alert admins (rate-limited), apologise to the user."""
from __future__ import annotations

import logging
import time
import traceback
from contextlib import suppress

from aiogram import Bot, Router
from aiogram.types import ErrorEvent

from bot.config import Config
from bot.i18n import t
from bot.services.notify import notify_admins
from bot.utils import h

logger = logging.getLogger(__name__)
router = Router(name="errors")

_ALERT_COOLDOWN = 60.0
_last_alert: dict[str, float] = {}


@router.errors()
async def on_error(event: ErrorEvent, bot: Bot, config: Config) -> bool:
    exc = event.exception
    logger.error("Unhandled error in update %s", event.update.update_id, exc_info=exc)

    key = f"{type(exc).__name__}:{exc}"[:200]
    now = time.monotonic()
    if now - _last_alert.get(key, 0.0) > _ALERT_COOLDOWN:
        _last_alert[key] = now
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-3000:]
        await notify_admins(
            bot,
            config.admin_ids,
            f"🚨 <b>Bot error</b> (update {event.update.update_id})\n<pre>{h(tb)}</pre>",
        )

    # Tell the user something went wrong
    upd = event.update
    with suppress(Exception):
        if upd.callback_query:
            await upd.callback_query.answer(t("en", "error_generic")[:190], show_alert=True)
        elif upd.message:
            await upd.message.answer(t("bn", "error_generic") + "\n" + t("en", "error_generic"))
    return True
