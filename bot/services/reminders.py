"""Hourly background job: remind users 24h before a proxy expires."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from aiogram import Bot

from bot.config import Config
from bot.db import queries
from bot.db.database import Database
from bot.i18n import t
from bot.services.notify import notify_admins, safe_send
from bot.utils import fmt_dt, h, proxy_line, to_db, utcnow

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 3600


async def send_due_reminders(bot: Bot, db: Database, config: Config) -> int:
    now = utcnow()
    rows = await queries.due_reminders(db, to_db(now), to_db(now + timedelta(hours=24)))
    sent = 0
    for r in rows:
        text = t(
            r["lang"],
            "expiry_reminder",
            order_id=r["order_id"],
            name=h(r["name"]),
            expires=fmt_dt(r["expires_at"], config.timezone),
            line=h(proxy_line(r)),
        )
        if await safe_send(bot, r["tg_id"], text):
            sent += 1
        await queries.mark_reminded(db, r["proxy_id"])  # mark even if blocked, avoid retry spam
        await asyncio.sleep(0.05)
    if rows:
        logger.info("Expiry reminders: %s due, %s delivered", len(rows), sent)
    return sent


async def reminder_loop(bot: Bot, db: Database, config: Config) -> None:
    while True:
        try:
            await send_due_reminders(bot, db, config)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Reminder job failed")
            await notify_admins(bot, config.admin_ids, f"⚠️ Reminder job failed: <code>{h(repr(exc))}</code>")
        await asyncio.sleep(INTERVAL_SECONDS)
