"""Entry point: python main.py"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, LinkPreviewOptions

from bot.config import Config, load_config
from bot.db.database import Database
from bot.handlers import admin, errors, user
from bot.middlewares import UserMiddleware
from bot.services.notify import notify_admins
from bot.services.provider import ProviderClient
from bot.services.proxy_checker import ProxyChecker
from bot.services.reminders import reminder_loop
from bot.utils import h

logger = logging.getLogger("proxybot")


def setup_logging(config: Config) -> None:
    Path(config.log_file).parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(name)s | %(message)s")
    file_handler = RotatingFileHandler(config.log_file, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
    file_handler.setFormatter(fmt)
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(config.log_level)
    root.addHandler(file_handler)
    root.addHandler(console)
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)


def build_dispatcher(config: Config, db: Database) -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage())
    dp["config"] = config
    dp["db"] = db
    dp["provider"] = ProviderClient(config.provider_api_base, config.provider_api_key, config.provider_timeout)
    dp["checker"] =ProxyChecker(config.proxy_check_enabled, config.proxy_check_url, config.proxy_check_timeout)

    mw = UserMiddleware(db, config)
    dp.message.outer_middleware(mw)
    dp.callback_query.outer_middleware(mw)

    # admin first so admin FSM/commands win; user router has the catch-all fallback
    dp.include_routers(admin.router, user.router, errors.router)
    return dp


async def main() -> None:
    config = load_config()
    setup_logging(config)

    db = Database(config.db_path)
    await db.connect()
    logger.info("Database ready at %s", config.db_path)

    bot = Bot(
        config.bot_token,
        default=DefaultBotProperties(
            parse_mode=ParseMode.HTML,
            link_preview=LinkPreviewOptions(is_disabled=True),
        ),
    )
    dp = build_dispatcher(config, db)

    reminder_task: asyncio.Task | None = None

    async def on_startup() -> None:
        nonlocal reminder_task
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Main menu"),
                BotCommand(command="cancel", description="Cancel"),
            ]
        )
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Главное меню"),
                BotCommand(command="cancel", description="Отмена"),
            ],
            language_code="ru",
        )
        reminder_task = asyncio.create_task(reminder_loop(bot, db, config))
        me = await bot.get_me()
        logger.info("Bot @%s started", me.username)
        await notify_admins(bot, config.admin_ids, "✅ Bot started. Use /admin to open the panel.")

    async def on_shutdown() -> None:
        if reminder_task:
            reminder_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reminder_task
        logger.info("Bot stopped")

    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)

    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    except Exception as exc:
        logger.critical("Polling crashed", exc_info=exc)
        with contextlib.suppress(Exception):
            await notify_admins(bot, config.admin_ids, f"🚨 <b>Bot crashed</b>: <code>{h(repr(exc))}</code>")
        raise
    finally:
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
