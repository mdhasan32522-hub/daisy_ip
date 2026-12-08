"""Automatic 12-hour catalog sync agent.

Every 12 hours (persisted in SQLite settings so 5h45m GitHub Actions restarts keep an exact schedule):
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

SYNC_INTERVAL_SECONDS = 12 * 3600
CHECK_POLL_SECONDS = 900  # check every 15 min whether 12h have elapsed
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
        base_cost = await provider.price(24, force=True)
    except ProviderError as exc:
        logger.warning("12h catalog sync failed: %s", exc.msg)
        if notify:
            await notify_admins(
                bot,
                config.admin_ids,
                f"⚠️ <b>12h Catalog Sync failed</b>: <code>{h(exc.msg)}</code>",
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

    ai_review = await ai_matcher.review_catalog_sync(api_products, live_locs, quota, str(base_cost))

    now_str = to_db(utcnow())
    markup = await queries.get_markup(db)
    sell_minor = apply_markup(base_cost if isinstance(base_cost, Decimal) else Decimal(str(base_cost)), markup)

    summary = {
        "ok": True,
        "synced_at": now_str,
        "quota": quota,
        "balance": balance,
        "locations_count": len(live_locs),
        "base_cost": str(base_cost),
        "sell_price": fmt_money(sell_minor, config.currency),
        "disabled_now": disabled_now,
        "enabled_now": enabled_now,
        "ai_summary": (ai_review or {}).get("summary", ""),
        "recommended_countries": (ai_review or {}).get("recommended_countries", []),
    }

    await queries.set_setting(db, _KEY_LAST_SYNC, now_str)
    await queries.set_setting(db, _KEY_AUTO_DISABLED, json.dumps(sorted(auto_disabled)))
    await queries.set_setting(db, _KEY_LAST_SUMMARY, json.dumps(summary, ensure_ascii=False))

    logger.info(
        "Catalog sync complete: quota=%s locs=%s base=%s disabled=%s enabled=%s",
        quota, len(live_locs), base_cost, disabled_now, enabled_now,
    )

    if notify:
        lines = [
            "🔄 <b>12h Provider & AI Catalog Sync</b>",
            f"📦 Quota: <b>{quota} IPs</b> · Balance: <b>{h(balance)} USD</b>",
            f"🌍 Live locations: <b>{len(live_locs)}</b>",
            f"💵 Base cost: <b>{base_cost} USD</b> → Sell: <b>{summary['sell_price']}</b>",
        ]
        if disabled_now:
            lines.append(f"🔴 Auto-disabled (unavailable): {', '.join(f'#{i}' for i in disabled_now)}")
        if enabled_now:
            lines.append(f"🟢 Auto-restored: {', '.join(f'#{i}' for i in enabled_now)}")
        if summary["ai_summary"]:
            lines.append(f"🤖 AI note: {h(summary['ai_summary'])}")
        if summary["recommended_countries"]:
            lines.append(f"💡 Suggested new locations: <code>{', '.join(summary['recommended_countries'])}</code>")
        if quota <= 5:
            lines.append("🚨 <b>Low provider quota — please top up soon!</b>")
        await notify_admins(bot, config.admin_ids, "\n".join(lines))

    return summary


async def _is_sync_due(db: Database) -> bool:
    last = await queries.get_setting(db, _KEY_LAST_SYNC)
    if not last:
        return True
    try:
        elapsed = (utcnow() - from_db(last)).total_seconds()
    except ValueError:
        return True
    return elapsed >= SYNC_INTERVAL_SECONDS


async def catalog_sync_loop(
    bot: Bot,
    db: Database,
    config: Config,
    provider: ProviderClient,
    ai_matcher: AiMatcher,
) -> None:
    """Background loop checking every 15m and running sync every 12h."""
    # Small startup delay so bot finishes initializing before network sync
    await asyncio.sleep(15)
    while True:
        try:
            if provider.enabled and await _is_sync_due(db):
                await sync_catalog_once(bot, db, config, provider, ai_matcher, notify=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Catalog sync loop iteration failed")
        await asyncio.sleep(CHECK_POLL_SECONDS)
