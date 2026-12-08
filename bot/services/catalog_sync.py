"""Automatic catalog sync agent (runs fresh on every ~5h45m bot startup cycle, ~4x/day).

On every startup (and every 5h40m if running continuously):
1. Refreshes live provider quota, live location inventory, and live auto base cost.
2. Synchronizes API product availability against real provider inventory (only re-enables products
   that were auto-disabled by the sync, never overriding manual admin disables).
3. Calls the AI Gateway to review stock health and suggest top available countries not yet listed.
4. Saves sync metadata and notifies admins with a concise report.
"""
from __future__ import annotations

import asyncio
import json
import logging
from decimal import Decimal

from aiogram import Bot

from bot.config import Config
from bot.db import queries
from bot.db.database import Database
from bot.services.ai_matcher import AiMatcher
from bot.services.notify import notify_admins
from bot.services.provider import ProviderClient, ProviderError, normalize_country_code
from bot.utils import apply_markup, fmt_money, from_db, h, to_db, utcnow

logger = logging.getLogger(__name__)

SYNC_INTERVAL_SECONDS = 340 * 60  # 5h40m: aligns with 5h45m GitHub Actions cycle (~4x/day)
STARTUP_COOLDOWN_SECONDS = 10 * 60  # avoid duplicate sync if restarted twice within 10 min
CHECK_POLL_SECONDS = 900  # check every 15 min for continuous runs
_KEY_LAST_SYNC = "last_catalog_sync_at"
_KEY_AUTO_DISABLED = "auto_disabled_api_products"
_KEY_LAST_SUMMARY = "last_catalog_sync_summary"


def _load_id_set(raw: str | None) -> set[int]:
    try:
        items = json.loads(raw or "[]")
        return {int(x) for x in items} if isinstance(items, list) else set()
    except (ValueError, TypeError):
        return set()


async def sync_catalog_once(
    bot: Bot,
    db: Database,
    config: Config,
    provider: ProviderClient,
    ai_matcher: AiMatcher,
    *,
    notify: bool = True,
) -> dict:
    """Run one full provider + AI catalog sync and return structured summary."""
    if not provider.enabled:
        return {"ok": False, "error": "Provider is not configured"}

    try:
        me = await provider.me()
        live_locs = await provider.locations(force=True)
        override = await queries.get_base_cost_override(db)
        base_cost = override if override is not None else await provider.price(24, force=True)
    except ProviderError as exc:
        logger.warning("Catalog sync failed: %s", exc.msg)
        if notify:
            await notify_admins(
                bot,
                config.admin_ids,
                f"⚠️ <b>Provider Catalog Sync failed</b>: <code>{h(exc.msg)}</code>",
            )
        return {"ok": False, "error": exc.msg}

    quota = int(me.get("short_nums") or 0)
    balance = me.get("balance", 0)
    live_codes = {loc["code"] for loc in live_locs}
    all_products = await queries.list_products(db)
    api_products = [p for p in all_products if p.get("source") == "api"]

    auto_disabled = _load_id_set(await queries.get_setting(db, _KEY_AUTO_DISABLED))
    disabled_now: list[int] = []
    enabled_now: list[int] = []

    for p in api_products:
        pid = int(p["id"])
        cc = normalize_country_code(str(p.get("country") or ""))
        in_live = (not live_codes) or (cc in live_codes)
        available = quota > 0 and in_live
        is_active = bool(p["is_active"])

        if not available and is_active:
            await queries.set_product_active(db, pid, False)
            auto_disabled.add(pid)
            disabled_now.append(pid)
            p["is_active"] = 0
        elif available and not is_active and pid in auto_disabled:
            await queries.set_product_active(db, pid, True)
            auto_disabled.discard(pid)
            enabled_now.append(pid)
            p["is_active"] = 1

    ai_active = ai_matcher.enabled and await queries.is_ai_enabled(db)
    ai_review = (
        await ai_matcher.review_catalog_sync(api_products, live_locs, quota, str(base_cost))
        if ai_active
        else None
    )

    now_str = to_db(utcnow())
    markup = await queries.get_markup(db)
    sell_minor = apply_markup(base_cost if isinstance(base_cost, Decimal) else Decimal(str(base_cost)), markup)

    us_available = (not live_codes) or ("US" in live_codes)
    summary = {
        "ok": True,
        "synced_at": now_str,
        "quota": quota,
        "balance": balance,
        "us_available": us_available,
        "base_cost": str(base_cost),
        "sell_price": fmt_money(sell_minor, config.currency),
        "disabled_now": disabled_now,
        "enabled_now": enabled_now,
        "ai_summary": (ai_review or {}).get("summary", ""),
        "recommended_us_states": (ai_review or {}).get("recommended_us_states", []),
    }

    await queries.set_setting(db, _KEY_LAST_SYNC, now_str)
    await queries.set_setting(db, _KEY_AUTO_DISABLED, json.dumps(sorted(auto_disabled)))
    await queries.set_setting(db, _KEY_LAST_SUMMARY, json.dumps(summary, ensure_ascii=False))

    logger.info(
        "Catalog sync complete: quota=%s us_available=%s base=%s disabled=%s enabled=%s",
        quota, us_available, base_cost, disabled_now, enabled_now,
    )

    if notify:
        lines = [
            "🔄 <b>Provider & AI Catalog Sync (USA)</b>",
            f"📦 Quota: <b>{quota} IPs</b> · Balance: <b>{h(balance)} USD</b>",
            f"🇺🇸 USA Inventory: <b>{'✅ Available' if us_available else '❌ Unavailable'}</b>",
            f"💵 Base cost: <b>{base_cost} USD</b> → Sell: <b>{summary['sell_price']}</b>",
        ]
        if disabled_now:
            lines.append(f"🔴 Auto-disabled (unavailable): {', '.join(f'#{i}' for i in disabled_now)}")
        if enabled_now:
            lines.append(f"🟢 Auto-restored: {', '.join(f'#{i}' for i in enabled_now)}")
        if summary["ai_summary"]:
            lines.append(f"🤖 AI note: {h(summary['ai_summary'])}")
        if summary["recommended_us_states"]:
            lines.append(f"💡 Suggested US states: <code>{', '.join(summary['recommended_us_states'])}</code>")
        if quota <= 5:
            lines.append("🚨 <b>Low provider quota — please top up soon!</b>")
        await notify_admins(bot, config.admin_ids, "\n".join(lines))

    return summary


async def _elapsed_since_last_sync(db: Database) -> float | None:
    last = await queries.get_setting(db, _KEY_LAST_SYNC)
    if not last:
        return None
    try:
        return (utcnow() - from_db(last)).total_seconds()
    except ValueError:
        return None


async def catalog_sync_loop(
    bot: Bot,
    db: Database,
    config: Config,
    provider: ProviderClient,
    ai_matcher: AiMatcher,
) -> None:
    """Run a fresh catalog sync on every bot startup (~4x/day with 5h45m restarts),
    with a short 10-minute cooldown against back-to-back manual restarts."""
    await asyncio.sleep(10)
    try:
        if provider.enabled:
            elapsed = await _elapsed_since_last_sync(db)
            if elapsed is None or elapsed >= STARTUP_COOLDOWN_SECONDS:
                await sync_catalog_once(bot, db, config, provider, ai_matcher, notify=True)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Startup catalog sync failed")

    while True:
        await asyncio.sleep(CHECK_POLL_SECONDS)
        try:
            if provider.enabled:
                elapsed = await _elapsed_since_last_sync(db)
                if elapsed is None or elapsed >= SYNC_INTERVAL_SECONDS:
                    await sync_catalog_once(bot, db, config, provider, ai_matcher, notify=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Catalog sync loop iteration failed")
