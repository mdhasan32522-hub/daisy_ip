"""Admin panel (only ADMIN_IDS). English-only UI."""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import sqlite3
import tempfile
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlparse

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, FSInputFile, Message

from bot.config import Config
from bot.db import queries
from bot.db.database import Database
from bot.handlers.common import safe_edit
from bot.i18n import t
from bot.keyboards.admin import (
    admin_menu,
    ai_control_kb,
    back_to_panel,
    base_cost_kb,
    broadcast_confirm_kb,
    cancel_admin,
    clean_dead_kb,
    deposit_kb,
    product_delete_confirm_kb,
    product_edit_kb,
    products_list_kb,
    provider_add_kb,
    proxy_guard_kb,
    skip_kb,
    source_kb,
    type_kb,
    user_card_kb,
)
from bot.keyboards.callbacks import Adm, AdmProduct, AdmSource, AdmType, Bcast, DepAction, UserAct
from bot.middlewares import IsAdmin
from bot.services.ai_matcher import AiMatcher
from bot.services.catalog_sync import sync_catalog_once
from bot.services.notify import safe_send
from bot.services.provider import ProviderClient, ProviderError, normalize_country_code, normalize_state_code
from bot.services.proxy_checker import ProxyChecker
from bot.services.purchase_api import resolve_base_cost
from bot.states import (
    AddProductSG,
    BalanceSG,
    BaseCostSG,
    BroadcastSG,
    EditProductSG,
    MarkupSG,
    ProviderCheckSG,
    ProxyGuardTestSG,
    RejectSG,
    UploadSG,
    UserLookupSG,
)
from bot.utils import (
    apply_markup,
    fmt_dt,
    fmt_money,
    h,
    local_midnight_utc,
    parse_int,
    parse_money,
    parse_proxy_line,
    to_db,
    utcnow,
)

logger = logging.getLogger(__name__)
router = Router(name="admin")
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())

PANEL_TEXT = "🛠 <b>Admin panel</b>"
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
_background: set[asyncio.Task] = set()


def _invalid_text_field(value: str, max_len: int) -> bool:
    return not value or len(value) > max_len or ":" in value


async def _panel_kb(db: Database):
    return admin_menu(maintenance=await queries.is_maintenance(db))


# ================= panel / cancel =================
@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext, db: Database) -> None:
    await state.clear()
    await message.answer(PANEL_TEXT, reply_markup=await _panel_kb(db))


@router.message(Command("cancel"), ~StateFilter(None))  # only intercept when an admin is mid-flow
async def admin_cancel_cmd(message: Message, state: FSMContext, db: Database) -> None:
    await state.clear()
    await message.answer("✖️ Cancelled.\n\n" + PANEL_TEXT, reply_markup=await _panel_kb(db))


@router.callback_query(Adm.filter(F.action.in_({"panel", "cancel"})))
async def cb_panel(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.clear()
    await cb.answer()
    await safe_edit(cb.message, PANEL_TEXT, await _panel_kb(db))


# ================= add product =================
@router.callback_query(Adm.filter(F.action == "add"))
async def add_start(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    await state.clear()
    await safe_edit(
        cb.message,
        "➕ <b>New product</b>\n\nChoose the product kind:\n"
        "📦 <b>Stock</b> — you upload proxies and set the price by hand.\n"
        "⚡ <b>API</b> — the bot buys from the provider when a customer orders; price = provider price × markup.",
        source_kb(),
    )


@router.callback_query(AdmSource.filter())
async def add_source(cb: CallbackQuery, callback_data: AdmSource, state: FSMContext) -> None:
    await cb.answer()
    source = "api" if callback_data.source == "api" else "stock"
    await state.set_state(AddProductSG.name)
    await state.update_data(source=source)
    example = "US Sticky 24h" if source == "api" else "USA Residential 30d"
    await safe_edit(
        cb.message,
        f"➕ <b>New {source.upper()} product</b>\n\nSend the product name (e.g. <i>{example}</i>):",
        cancel_admin(),
    )


@router.message(AddProductSG.name)
async def add_name(message: Message, state: FSMContext) -> None:
    name = (message.text or "").strip()
    if _invalid_text_field(name, 60):
        await message.answer("❌ Name must be 1–60 chars and must not contain ':'.", reply_markup=cancel_admin())
        return
    await state.update_data(name=name)
    await state.set_state(AddProductSG.country)
    await message.answer("🌍 Send the country (max 20 chars, e.g. <i>USA</i> or <i>🇺🇸 USA</i>):", reply_markup=cancel_admin())


@router.message(AddProductSG.country)
async def add_country(message: Message, state: FSMContext) -> None:
    country = (message.text or "").strip()
    # country goes into callback_data (64-byte limit) -> keep it short
    if _invalid_text_field(country, 20) or len(country.encode()) > 48:
        await message.answer("❌ Country must be short (≤20 chars) and must not contain ':'.", reply_markup=cancel_admin())
        return
    await state.update_data(country=country)
    if (await state.get_data()).get("source") == "api":
        cc = normalize_country_code(country)
        await state.set_state(AddProductSG.region)
        await message.answer(
            f"🌍 Country code detected: <code>{h(cc)}</code>\n\n"
            "📍 Send the <b>state/region code</b> (optional, e.g. <code>CA</code>, <code>NY</code>), or press Skip for any state:",
            reply_markup=skip_kb(),
        )
        return
    await state.set_state(AddProductSG.ptype)
    await message.answer("🔧 Choose the proxy type:", reply_markup=type_kb())


# ---- Provider Short-Term (24h) API product: optional state -> auto Base Cost x Markup ----
async def _finish_api_product(
    target: Message,
    admin_id: int,
    state: FSMContext,
    db: Database,
    config: Config,
    provider: ProviderClient,
    state_code: str,
) -> None:
    d = await state.get_data()
    await state.clear()
    sc = normalize_state_code(state_code)
    hours = 24
    pid = await queries.create_api_product(
        db, d["name"], d["country"], sc, "", "", hours, 0
    )
    logger.info("Admin %s created API product #%s (%s / %s)", admin_id, pid, d["country"], sc or "ANY")
    p = await queries.get_product(db, pid)
    markup = await queries.get_markup(db)
    text = f"✅ <b>API product live!</b>\n\n{_product_text(p, config.currency)}"

    try:
        base = await resolve_base_cost(db, provider, hours)
        sell = apply_markup(base, markup)
        override = await queries.get_base_cost_override(db)
        mode = "manual override" if override is not None else "auto"
        text += (
            f"\n\n💵 <b>Auto pricing</b>\n"
            f"Base cost ({mode}): <b>{base} USD</b>\n"
            f"Markup: <b>{format(markup.normalize(), 'f')}%</b>\n"
            f"Customer price: <b>{fmt_money(sell, config.currency)}</b>"
        )
    except ProviderError as exc:
        text += f"\n\n⚠️ Could not fetch auto base cost: <code>{h(exc.msg)}</code>"

    if provider.enabled:
        avail, _ = await provider.check_location_available(p["country"], sc)
        if avail is True:
            text += "\n🔎 Provider inventory: <b>✅ location available</b>"
        elif avail is False:
            text += "\n⚠️ Provider inventory: <b>location not found right now</b> (check country/state code)."
        try:
            me = await provider.me()
            text += f"\n📦 Remaining short-term quota: <b>{me.get('short_nums', 0)} IPs</b>"
        except ProviderError as exc:
            text += f"\n⚠️ Could not check provider account: <code>{h(exc.msg)}</code>"
    else:
        text += "\n\n⚠️ Provider credentials (PROVIDER_API_BASE + PROVIDER_EMAIL/PROVIDER_PASSWORD or PROVIDER_TOKEN) are not configured, so this product stays hidden from customers."

    await target.answer(text, reply_markup=await _panel_kb(db))


@router.callback_query(Adm.filter(F.action == "skip"), StateFilter(AddProductSG.region))
async def api_filter_skip(
    cb: CallbackQuery, state: FSMContext, db: Database, config: Config, provider: ProviderClient
) -> None:
    await cb.answer()
    if cb.message:
        await _finish_api_product(cb.message, cb.from_user.id, state, db, config, provider, "")


@router.message(AddProductSG.region)
async def api_filter_value(
    message: Message, state: FSMContext, db: Database, config: Config, provider: ProviderClient
) -> None:
    value = (message.text or "").strip()
    if not value or len(value) > 20 or ":" in value:
        await message.answer("❌ Send a short state/region code (e.g. CA, NY) or press Skip.", reply_markup=skip_kb())
        return
    await _finish_api_product(message, message.from_user.id, state, db, config, provider, value)


@router.callback_query(AddProductSG.ptype, AdmType.filter())
async def add_type(cb: CallbackQuery, callback_data: AdmType, state: FSMContext) -> None:
    await cb.answer()
    await state.update_data(ptype=callback_data.ptype)
    await state.set_state(AddProductSG.duration)
    await safe_edit(cb.message, f"Type: <b>{callback_data.ptype}</b>\n\n⏳ Send duration in days (e.g. 30):", cancel_admin())


@router.message(AddProductSG.duration)
async def add_duration(message: Message, state: FSMContext, config: Config) -> None:
    days = parse_int(message.text)
    if days is None or not 1 <= days <= 3650:
        await message.answer("❌ Send a whole number of days between 1 and 3650.", reply_markup=cancel_admin())
        return
    await state.update_data(duration=days)
    await state.set_state(AddProductSG.price)
    await message.answer(f"💵 Send the price in {config.currency} (e.g. 350 or 349.99):", reply_markup=cancel_admin())


@router.message(AddProductSG.price)
async def add_price(message: Message, state: FSMContext, db: Database, config: Config) -> None:
    price = parse_money(message.text)
    if price is None:
        await message.answer("❌ Invalid price.", reply_markup=cancel_admin())
        return
    d = await state.get_data()
    await state.clear()
    pid = await queries.create_product(db, d["name"], d["country"], d["ptype"], d["duration"], price)
    logger.info("Admin %s created product #%s", message.from_user.id, pid)
    await message.answer(
        f"✅ Product #{pid} created:\n<b>{h(d['name'])}</b> · {h(d['country'])} · {d['ptype']} · "
        f"{d['duration']} days · {fmt_money(price, config.currency)}\n\nNow use 📤 Upload stock to add proxies.",
        reply_markup=await _panel_kb(db),
    )


# ================= products: list / edit / toggle =================
@router.callback_query(Adm.filter(F.action == "products"))
async def products_list(cb: CallbackQuery, state: FSMContext, db: Database, config: Config) -> None:
    await state.clear()
    await cb.answer()
    products = await queries.list_products(db)
    if not products:
        await safe_edit(cb.message, "No products yet. Use ➕ Add product.", back_to_panel())
        return
    await safe_edit(cb.message, "✏️ Choose a product to edit:", products_list_kb(products, "view", config.currency))


def _product_text(p: dict, currency: str) -> str:
    if p.get("source") == "api":
        cc = normalize_country_code(str(p.get("country") or ""))
        st = f"state: {h(p['region'])}" if p.get("region") else "any state"
        return (
            f"⚡ <b>#{p['id']} {h(p['name'])}</b> (Provider API)\n"
            f"🌍 {h(p['country'])} (<code>{h(cc)}</code>) · 📍 {st}\n"
            f"⏳ {p.get('duration_hours') or 24} hours\n"
            f"💵 Price: automatic (provider base cost × markup)\n"
            f"Status: {'🟢 active' if p['is_active'] else '🔴 disabled'}"
        )
    return (
        f"📦 <b>#{p['id']} {h(p['name'])}</b>\n"
        f"🌍 {h(p['country'])} · 🔧 {p['type']}\n"
        f"⏳ {p['duration_days']} days · 💵 {fmt_money(p['price'], currency)}\n"
        f"📊 Available stock: {p['stock']}\n"
        f"Status: {'🟢 active' if p['is_active'] else '🔴 disabled'}"
    )


@router.callback_query(AdmProduct.filter(F.action == "view"))
async def product_view(cb: CallbackQuery, callback_data: AdmProduct, state: FSMContext, db: Database, config: Config) -> None:
    await state.clear()
    await cb.answer()
    p = await queries.get_product(db, callback_data.product_id)
    if not p:
        await safe_edit(cb.message, "Product not found.", back_to_panel())
        return
    await safe_edit(cb.message, _product_text(p, config.currency), product_edit_kb(p))


@router.callback_query(AdmProduct.filter(F.action == "toggle"))
async def product_toggle(cb: CallbackQuery, callback_data: AdmProduct, db: Database, config: Config) -> None:
    await queries.toggle_product(db, callback_data.product_id)
    p = await queries.get_product(db, callback_data.product_id)
    if not p:
        await cb.answer("Not found", show_alert=True)
        return
    await cb.answer("Enabled" if p["is_active"] else "Disabled")
    await safe_edit(cb.message, _product_text(p, config.currency), product_edit_kb(p))


@router.callback_query(AdmProduct.filter(F.action == "delete"))
async def product_delete_confirm(cb: CallbackQuery, callback_data: AdmProduct, db: Database) -> None:
    p = await queries.get_product(db, callback_data.product_id)
    if not p:
        await cb.answer("Not found", show_alert=True)
        return
    await cb.answer()
    extra = (
        f"\nThis will also remove <b>{p['stock']}</b> unsold stock proxies."
        if p.get("source") != "api" and p.get("stock", 0) > 0
        else ""
    )
    await safe_edit(
        cb.message,
        f"⚠️ <b>Delete product #{p['id']} ({h(p['name'])})?</b>{extra}\n\n"
        "If this product has past orders, it will be disabled instead of permanently deleted.",
        product_delete_confirm_kb(p["id"]),
    )


@router.callback_query(AdmProduct.filter(F.action == "delok"))
async def product_delete_exec(cb: CallbackQuery, callback_data: AdmProduct, db: Database, config: Config) -> None:
    p = await queries.get_product(db, callback_data.product_id)
    if not p:
        await cb.answer("Not found", show_alert=True)
        return
    deleted, orders = await queries.delete_product(db, callback_data.product_id)
    if deleted:
        await cb.answer("Deleted 🗑️")
        logger.info("Admin %s deleted product #%s", cb.from_user.id, callback_data.product_id)
        products = await queries.list_products(db)
        if not products:
            await safe_edit(cb.message, "🗑️ Product deleted. No products left.", back_to_panel())
        else:
            await safe_edit(cb.message, "🗑️ Product deleted.\n\n✏️ Choose a product:", products_list_kb(products, "view", config.currency))
    else:
        await cb.answer("Disabled (has orders)", show_alert=True)
        p_after = await queries.get_product(db, callback_data.product_id)
        await safe_edit(
            cb.message,
            f"⚠️ Cannot hard-delete product #{callback_data.product_id} because it has <b>{orders}</b> historical order(s). "
            "It has been <b>disabled</b> instead.\n\n" + _product_text(p_after, config.currency),
            product_edit_kb(p_after),
        )


_EDIT_PROMPTS = {
    "price": ("price", "💵 Send the new price ({currency}):"),
    "duration": ("duration_days", "⏳ Send the new duration in days:"),
    "hours": ("duration_hours", "⏳ Send the new duration in hours (short-term default is 24):"),
    "region": ("region", "📍 Send the new state/region code (e.g. CA, NY) or <code>-</code> for any state:"),
    "name": ("name", "📝 Send the new name (max 60 chars):"),
    "country": ("country", "🌍 Send the new country (max 20 chars, e.g. US or 🇺🇸 US):"),
}


@router.callback_query(AdmProduct.filter(F.action.in_(set(_EDIT_PROMPTS))))
async def product_edit_start(cb: CallbackQuery, callback_data: AdmProduct, state: FSMContext, config: Config) -> None:
    field, prompt = _EDIT_PROMPTS[callback_data.action]
    await cb.answer()
    await state.set_state(EditProductSG.value)
    await state.update_data(product_id=callback_data.product_id, field=field)
    await safe_edit(cb.message, prompt.format(currency=config.currency), cancel_admin())


@router.message(EditProductSG.value)
async def product_edit_value(message: Message, state: FSMContext, db: Database, config: Config) -> None:
    d = await state.get_data()
    field, pid = d["field"], d["product_id"]
    raw = (message.text or "").strip()
    value: object
    if field == "price":
        value = parse_money(raw)
        if value is None:
            await message.answer("❌ Invalid price.", reply_markup=cancel_admin())
            return
    elif field == "duration_days":
        value = parse_int(raw)
        if value is None or not 1 <= value <= 3650:
            await message.answer("❌ Send 1–3650.", reply_markup=cancel_admin())
            return
    elif field == "duration_hours":
        value = parse_int(raw)
        if value is None or not 1 <= value <= 8760:
            await message.answer("❌ Send 1–8760.", reply_markup=cancel_admin())
            return
        await queries.update_product(db, pid, "duration_days", max(1, -(-value // 24)))
    elif field == "region":
        if raw in {"-", "none", "any", ""}:
            value = None
        elif len(raw) > 20 or ":" in raw:
            await message.answer("❌ Send a short state/region code (≤20 chars) or '-'.", reply_markup=cancel_admin())
            return
        else:
            value = normalize_state_code(raw) or None
    elif field == "name":
        if _invalid_text_field(raw, 60):
            await message.answer("❌ 1–60 chars, no ':'.", reply_markup=cancel_admin())
            return
        value = raw
    else:  # country
        if _invalid_text_field(raw, 20) or len(raw.encode()) > 48:
            await message.answer("❌ ≤20 chars, no ':'.", reply_markup=cancel_admin())
            return
        value = raw
    await queries.update_product(db, pid, field, value)
    await state.clear()
    p = await queries.get_product(db, pid)
    logger.info("Admin %s updated product #%s %s", message.from_user.id, pid, field)
    await message.answer("✅ Updated.\n\n" + _product_text(p, config.currency), reply_markup=product_edit_kb(p))


# ================= upload stock =================
@router.callback_query(Adm.filter(F.action == "upload"))
async def upload_choose(cb: CallbackQuery, state: FSMContext, db: Database, config: Config) -> None:
    await state.clear()
    await cb.answer()
    products = await queries.list_products(db)
    if not products:
        await safe_edit(cb.message, "No products yet. Use ➕ Add product first.", back_to_panel())
        return
    await safe_edit(cb.message, "📤 Choose the product to upload stock for:", products_list_kb(products, "upload", config.currency))


@router.callback_query(AdmProduct.filter(F.action == "upload"))
async def upload_start(cb: CallbackQuery, callback_data: AdmProduct, state: FSMContext, db: Database) -> None:
    p = await queries.get_product(db, callback_data.product_id)
    if not p:
        await cb.answer("Not found", show_alert=True)
        return
    if p.get("source") == "api":
        await cb.answer("API products have no stock — the bot buys proxies live.", show_alert=True)
        return
    await cb.answer()
    await state.set_state(UploadSG.data)
    await state.update_data(product_id=p["id"])
    await safe_edit(
        cb.message,
        f"📤 Upload stock for <b>#{p['id']} {h(p['name'])}</b>\n\n"
        "Send proxies as text or a <b>.txt</b> file, one per line:\n<code>host:port:user:pass</code>",
        cancel_admin(),
    )


@router.message(UploadSG.data, F.document | F.text)
async def upload_data(message: Message, state: FSMContext, bot: Bot, db: Database) -> None:
    if message.document:
        doc = message.document
        if not (doc.file_name or "").lower().endswith(".txt"):
            await message.answer("❌ Please send a .txt file.", reply_markup=cancel_admin())
            return
        if (doc.file_size or 0) > MAX_UPLOAD_BYTES:
            await message.answer("❌ File too large (max 5 MB).", reply_markup=cancel_admin())
            return
        buf = await bot.download(doc)
        content = buf.read().decode("utf-8", errors="ignore") if buf else ""
    else:
        content = message.text or ""

    entries: list[tuple[str, int, str, str]] = []
    invalid = 0
    for line in content.lstrip("﻿").splitlines():
        if not line.strip() or line.strip().startswith("#"):
            continue
        parsed = parse_proxy_line(line)
        if parsed is None:
            invalid += 1
        else:
            entries.append(parsed)

    if not entries:
        await message.answer(f"❌ No valid lines found ({invalid} invalid). Format: host:port:user:pass", reply_markup=cancel_admin())
        return

    pid = (await state.get_data())["product_id"]
    added = await queries.add_proxies(db, pid, entries)
    skipped = len(entries) - added
    await state.clear()
    p = await queries.get_product(db, pid)
    logger.info("Admin %s uploaded stock to #%s: +%s, dup %s, invalid %s", message.from_user.id, pid, added, skipped, invalid)
    await message.answer(
        f"✅ Stock upload for <b>{h(p['name'])}</b>\n"
        f"➕ Added: <b>{added}</b>\n♻️ Skipped duplicates: <b>{skipped}</b>\n⚠️ Invalid lines: <b>{invalid}</b>\n"
        f"📊 Available now: <b>{p['stock']}</b>",
        reply_markup=await _panel_kb(db),
    )


@router.message(UploadSG.data)
async def upload_wrong(message: Message) -> None:
    await message.answer("❌ Send text or a .txt file.", reply_markup=cancel_admin())


# ================= deposits =================
METHOD_NAMES = {"bkash": "bKash", "nagad": "Nagad", "usdt": "USDT (TRC20)", "usdt_bep20": "USDT (BEP20)"}


def _deposit_text(d: dict, config: Config) -> str:
    who = f"@{h(d['username'])}" if d.get("username") else "no username"
    return (
        f"💳 <b>Deposit #{d['id']}</b> — {d['status']}\n"
        f"User: <code>{d['tg_id']}</code> ({who})\n"
        f"Method: {METHOD_NAMES.get(d['method'], d['method'])}\n"
        f"Amount: <b>{fmt_money(d['amount'], config.currency)}</b>\n"
        f"TrxID: <code>{h(d['trx_id'])}</code>\n"
        f"Created: {fmt_dt(d['created_at'], config.timezone)}"
    )


@router.callback_query(Adm.filter(F.action == "deposits"))
async def deposits_list(cb: CallbackQuery, db: Database, config: Config) -> None:
    await cb.answer()
    rows, total = await queries.pending_deposits(db, limit=10)
    if not rows:
        await safe_edit(cb.message, "✅ No pending deposits.", back_to_panel())
        return
    await safe_edit(cb.message, f"💳 Pending deposits: <b>{total}</b> (showing {len(rows)})", back_to_panel())
    for d in rows:
        await cb.message.answer(_deposit_text(d, config), reply_markup=deposit_kb(d["id"]))


@router.callback_query(DepAction.filter(F.action == "ok"))
async def deposit_approve(cb: CallbackQuery, callback_data: DepAction, bot: Bot, db: Database, config: Config) -> None:
    dep = await queries.approve_deposit(db, callback_data.deposit_id)
    if dep is None:
        await cb.answer("Already processed.", show_alert=True)
        cur = await queries.get_deposit(db, callback_data.deposit_id)
        if cur:
            await safe_edit(cb.message, _deposit_text(cur, config))
        return
    await cb.answer("Approved ✅")
    logger.info("Admin %s approved deposit #%s (%s)", cb.from_user.id, dep["id"], dep["amount"])
    await safe_edit(cb.message, _deposit_text(dep, config) + f"\n\n✅ Approved by <code>{cb.from_user.id}</code>")
    await safe_send(
        bot,
        dep["tg_id"],
        t(
            dep["lang"],
            "deposit_approved",
            id=dep["id"],
            amount=fmt_money(dep["amount"], config.currency),
            balance=fmt_money(dep["new_balance"], config.currency),
        ),
    )


@router.callback_query(DepAction.filter(F.action == "no"))
async def deposit_reject_start(cb: CallbackQuery, callback_data: DepAction, state: FSMContext, db: Database) -> None:
    dep = await queries.get_deposit(db, callback_data.deposit_id)
    if dep is None or dep["status"] != "pending":
        await cb.answer("Already processed.", show_alert=True)
        return
    await cb.answer()
    await state.set_state(RejectSG.reason)
    await state.update_data(deposit_id=dep["id"])
    await cb.message.answer(
        f"❌ Rejecting deposit #{dep['id']}.\nSend the reason for the user (or <code>-</code> for none):",
        reply_markup=cancel_admin(),
    )


@router.message(RejectSG.reason)
async def deposit_reject_reason(message: Message, state: FSMContext, bot: Bot, db: Database, config: Config) -> None:
    reason = (message.text or "").strip()[:300]
    reason_db = None if reason in {"", "-"} else reason
    dep_id = (await state.get_data())["deposit_id"]
    await state.clear()
    dep = await queries.reject_deposit(db, dep_id, reason_db)
    if dep is None:
        await message.answer("Already processed by another admin.", reply_markup=await _panel_kb(db))
        return
    logger.info("Admin %s rejected deposit #%s", message.from_user.id, dep_id)
    await message.answer(f"❌ Deposit #{dep_id} rejected.", reply_markup=await _panel_kb(db))
    await safe_send(
        bot,
        dep["tg_id"],
        t(
            dep["lang"],
            "deposit_rejected",
            id=dep["id"],
            amount=fmt_money(dep["amount"], config.currency),
            reason=h(reason_db) if reason_db else t(dep["lang"], "no_reason"),
        ),
    )


# ================= stats =================
@router.callback_query(Adm.filter(F.action == "stats"))
async def stats(cb: CallbackQuery, db: Database, config: Config) -> None:
    await cb.answer()
    cur = config.currency
    now = utcnow()
    today = await queries.sales_since(db, local_midnight_utc(config.timezone))
    d7 = await queries.sales_since(db, to_db(now - timedelta(days=7)))
    d30 = await queries.sales_since(db, to_db(now - timedelta(days=30)))
    g = await queries.general_stats(db)
    stock = await queries.stock_report(db)

    lines = [
        "📊 <b>Stats</b>",
        "",
        f"Today: {today[0]} sales · {fmt_money(today[1], cur)}",
        f"7 days: {d7[0]} sales · {fmt_money(d7[1], cur)}",
        f"30 days: {d30[0]} sales · {fmt_money(d30[1], cur)}",
        f"All time: {g['orders_all']} sales · {fmt_money(g['revenue_all'], cur)}",
        f"💹 Total profit (API sales, {g['api_orders']} orders): <b>{fmt_money(g['profit_all'], cur)}</b>",
        "",
        f"👥 Users: {g['users']} (banned {g['banned']})",
        f"💰 User balances held: {fmt_money(g['balances'], cur)}",
        f"💳 Pending deposits: {g['pending']}",
        "",
        "<b>Stock per product</b> (available / sold / dead)",
    ]
    for s in stock:
        mark = "🟢" if s["is_active"] else "🔴"
        lines.append(
            f"{mark} #{s['id']} {h(s['country'])} · {h(s['name'])}: "
            f"<b>{s['available'] or 0}</b> / {s['sold'] or 0} / {s['dead'] or 0}"
        )
    if not stock:
        lines.append("— no products —")
    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:3990] + "\n…"
    await safe_edit(cb.message, text, back_to_panel())


# ================= markup / provider balance =================
@router.callback_query(Adm.filter(F.action == "markup"))
async def markup_start(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await cb.answer()
    markup = await queries.get_markup(db)
    mult = (1 + markup / 100).normalize()
    await state.set_state(MarkupSG.value)
    await safe_edit(
        cb.message,
        f"💹 <b>Markup</b>\n\nCurrent markup: <b>{format(markup.normalize(), 'f')}%</b> "
        f"(customer price = provider price × {format(mult, 'f')}).\n\n"
        "Send the new markup in % (e.g. <code>225</code>). It applies to all API products immediately.",
        cancel_admin(),
    )


@router.message(MarkupSG.value)
async def markup_value(message: Message, state: FSMContext, db: Database) -> None:
    raw = (message.text or "").strip().replace(",", ".").rstrip("%")
    try:
        value = Decimal(raw)
    except InvalidOperation:
        value = Decimal(-1)
    if not value.is_finite() or not 0 <= value <= 10000:
        await message.answer("❌ Send a number between 0 and 10000 (0 = sell at provider price).", reply_markup=cancel_admin())
        return
    await queries.set_markup(db, value)
    await state.clear()
    logger.info("Admin %s set markup to %s%%", message.from_user.id, value)
    await message.answer(
        f"✅ Markup is now <b>{format(value.normalize(), 'f')}%</b> "
        f"(price = provider price × {format((1 + value / 100).normalize(), 'f')}).",
        reply_markup=await _panel_kb(db),
    )


@router.callback_query(Adm.filter(F.action == "provbal"))
async def provider_balance(
    cb: CallbackQuery, db: Database, config: Config, provider: ProviderClient, ai_matcher: AiMatcher
) -> None:
    await cb.answer()
    if not provider.enabled:
        await safe_edit(
            cb.message,
            "⚠️ Provider credentials are not configured.\n"
            "Set <code>PROVIDER_API_BASE</code> + <code>PROVIDER_EMAIL</code> + <code>PROVIDER_PASSWORD</code> "
            "(or <code>PROVIDER_TOKEN</code>) in secrets.",
            back_to_panel(),
        )
        return
    try:
        me = await provider.me()
    except ProviderError as exc:
        await safe_edit(cb.message, f"❌ Provider error: <code>{h(exc.msg)}</code>", back_to_panel())
        return
    base = await resolve_base_cost(db, provider, 24)
    override = await queries.get_base_cost_override(db)
    base_label = "Override" if override is not None else "Auto"
    markup = await queries.get_markup(db)
    sell = apply_markup(base, markup)
    ai_on = ai_matcher.enabled and await queries.is_ai_enabled(db)
    ai_status = "🟢 active" if ai_on else ("⏸ paused" if ai_matcher.enabled else "⚪ disabled")
    await safe_edit(
        cb.message,
        f"🏦 <b>Provider Status</b>\n\n"
        f"Account: {h(me.get('nickname') or me.get('email'))} (id {h(me.get('id_user'))})\n"
        f"USDT Balance: <b>{h(me.get('balance'))} USD</b>\n"
        f"Short-Term 24h Quota: <b>{h(me.get('short_nums', 0))} IPs</b>\n\n"
        f"💵 Base Cost ({base_label}): <b>{base} USD</b> / IP\n"
        f"💹 Markup: <b>{format(markup.normalize(), 'f')}%</b> → Sell: <b>{fmt_money(sell, config.currency)}</b>\n"
        f"🤖 AI Smart Matcher: {ai_status}",
        back_to_panel(),
    )


@router.callback_query(Adm.filter(F.action == "provsync"))
async def provider_sync_now(
    cb: CallbackQuery,
    bot: Bot,
    db: Database,
    config: Config,
    provider: ProviderClient,
    ai_matcher: AiMatcher,
) -> None:
    await cb.answer("Syncing…")
    if not provider.enabled:
        await safe_edit(cb.message, "⚠️ Provider credentials are not configured.", back_to_panel())
        return
    await safe_edit(cb.message, "🔄 Syncing live provider stock, base cost, and AI review…")
    res = await sync_catalog_once(bot, db, config, provider, ai_matcher, notify=False)
    if not res.get("ok"):
        await safe_edit(cb.message, f"❌ Sync failed: <code>{h(res.get('error'))}</code>", back_to_panel())
        return
    lines = [
        "✅ <b>Provider & AI Catalog Sync Complete (USA)</b>",
        f"🕒 Synced: {fmt_dt(res['synced_at'], config.timezone)}",
        f"📦 Quota: <b>{res['quota']} IPs</b> · Balance: <b>{h(res['balance'])} USD</b>",
        f"🇺🇸 USA Inventory: <b>{'✅ Available' if res.get('us_available') else '❌ Unavailable'}</b>",
        f"💵 Base cost: <b>{res['base_cost']} USD</b> → Sell: <b>{res['sell_price']}</b>",
    ]
    if res["disabled_now"]:
        lines.append(f"🔴 Auto-disabled: {', '.join(f'#{i}' for i in res['disabled_now'])}")
    if res["enabled_now"]:
        lines.append(f"🟢 Auto-restored: {', '.join(f'#{i}' for i in res['enabled_now'])}")
    if res["ai_summary"]:
        lines.append(f"🤖 AI note: {h(res['ai_summary'])}")
    if res.get("recommended_us_states"):
        lines.append(f"💡 Suggested US states: <code>{', '.join(res['recommended_us_states'])}</code>")
    await safe_edit(cb.message, "\n".join(lines), back_to_panel())


@router.callback_query(Adm.filter(F.action == "rawprice"))
async def raw_price(cb: CallbackQuery, db: Database, config: Config, provider: ProviderClient) -> None:
    await cb.answer()
    if not provider.enabled:
        await safe_edit(cb.message, "⚠️ Provider credentials are not configured.", back_to_panel())
        return
    products = [p for p in await queries.list_products(db) if p.get("source") == "api"]
    markup = await queries.get_markup(db)
    override = await queries.get_base_cost_override(db)
    base = await resolve_base_cost(db, provider, 24, force=True)
    _, tiers = await provider.fetch_pricing_tiers()
    mode = "Override" if override is not None else "Auto"
    lines = [
        f"🔎 <b>Provider Raw Price ({mode})</b>",
        f"Active Base Cost: <b>{base} USD</b> / IP",
        f"Markup: <b>{format(markup.normalize(), 'f')}%</b>",
    ]
    if tiers:
        tier_str = " · ".join(f"{ips}IP=${unit}" for ips, unit, _ in tiers[:4])
        lines.append(f"Provider tiers: <code>{h(tier_str)}</code>")
    lines.append("")
    for p in products[:30]:
        hours = int(p.get("duration_hours") or 24)
        st = f"/{p['region']}" if p.get("region") else ""
        head = f"#{p['id']} {h(p['name'])} ({h(normalize_country_code(p['country']))}{h(st)}, {hours}h)"
        sell = apply_markup(base, markup)
        lines.append(
            f"{head}\n   Base: <b>{base} USD</b> → Customer: <b>{fmt_money(sell, config.currency)}</b>"
        )
    if not products:
        lines.append("— no API products —")
    await safe_edit(cb.message, "\n".join(lines)[:4000], back_to_panel())


# ================= provider api checker =================
@router.callback_query(Adm.filter(F.action == "provchk"))
async def provchk_start(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    await state.clear()
    await state.set_state(ProviderCheckSG.link)
    await safe_edit(
        cb.message,
        "🧪 <b>Provider API Checker</b>\n\nStep 1/2: send the provider base link "
        "(e.g. <code>https://provider.example.com</code>).",
        cancel_admin(),
    )


@router.message(ProviderCheckSG.link)
async def provchk_link(message: Message, state: FSMContext) -> None:
    link = (message.text or "").strip().rstrip("/")
    parsed = urlparse(link)
    if parsed.scheme != "https" or not parsed.netloc or len(link) > 300:
        await message.answer("❌ Send a valid <code>https://</code> link.", reply_markup=cancel_admin())
        return
    await state.update_data(base=link)
    await state.set_state(ProviderCheckSG.key)
    await message.answer(
        "Step 2/2: send provider <code>email:password</code> OR a Bearer <b>Token</b>.\n"
        "I will delete your message right after reading it. Credentials are never saved.",
        reply_markup=cancel_admin(),
    )


@router.message(ProviderCheckSG.key)
async def provchk_key(message: Message, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    try:
        await message.delete()  # do not leave credentials in the chat
    except Exception:  # noqa: BLE001
        pass
    if not raw or len(raw) > 500 or any(c.isspace() for c in raw):
        await message.answer("❌ Invalid format. Send <code>email:password</code> or a Bearer token.", reply_markup=cancel_admin())
        return
    data = await state.get_data()
    base = data["base"]
    if ":" in raw and "@" in raw.split(":", 1)[0]:
        email, pwd = raw.split(":", 1)
        client = ProviderClient(base, email=email, password=pwd)
    else:
        client = ProviderClient(base, api_key=raw)
    try:
        me = await client.me()  # live, read-only account check
    except ProviderError as exc:
        await state.clear()
        await message.answer(
            f"❌ Check failed for <code>{h(base)}</code>\n<code>{h(exc.msg)}</code>",
            reply_markup=back_to_panel(),
        )
        return
    nickname = str(me.get("nickname") or me.get("email") or "")
    await state.update_data(nickname=nickname)
    await state.set_state(None)
    await message.answer(
        "✅ <b>Provider credentials work</b> (read-only check)\n\n"
        f"Link: <code>{h(base)}</code>\n"
        f"Account: {h(nickname)} (id {h(me.get('id_user'))})\n"
        f"USDT Balance: <b>{h(me.get('balance'))} USD</b>\n"
        f"Short-Term 24h Quota: <b>{h(me.get('short_nums', 0))} IPs</b>",
        reply_markup=provider_add_kb(),
    )


@router.callback_query(Adm.filter(F.action == "provadd"))
async def provadd(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    data = await state.get_data()
    base = data.get("base")
    if not base:
        await cb.answer("Run the checker again", show_alert=True)
        return
    try:
        items = json.loads(await queries.get_setting(db, "provider_list", "[]") or "[]")
    except ValueError:
        items = []
    if any(i.get("base") == base for i in items):
        await cb.answer("Already in the list", show_alert=True)
        return
    items.append({"base": base, "nickname": data.get("nickname", "")})
    await queries.set_setting(db, "provider_list", json.dumps(items))
    await state.clear()
    await cb.answer("Added")
    await safe_edit(
        cb.message,
        f"✅ Added to Provider Lists: <code>{h(base)}</code>\n\n"
        f"Total providers: {len(items)}\n"
        "ℹ️ Credentials are not stored. Set PROVIDER_API_BASE + PROVIDER_EMAIL/PROVIDER_PASSWORD (or PROVIDER_TOKEN) in secrets.",
        back_to_panel(),
    )


# ================= missing admin controls: base cost / AI / orders / dead stock / maint / backup =================
@router.callback_query(Adm.filter(F.action == "basecost"))
async def basecost_start(cb: CallbackQuery, state: FSMContext, db: Database, provider: ProviderClient) -> None:
    await cb.answer()
    override = await queries.get_base_cost_override(db)
    auto_cost = await provider.price(24) if provider.enabled else Decimal("0.10")
    await state.set_state(BaseCostSG.value)
    cur = f"<b>{override} USD</b> (manual override)" if override is not None else f"<b>{auto_cost} USD</b> (automatic)"
    await safe_edit(
        cb.message,
        f"💵 <b>API Base Cost</b>\n\n"
        f"Current: {cur}\n"
        f"Live auto base cost: <b>{auto_cost} USD</b> / IP\n\n"
        "Send a new per-IP base cost in USD (e.g. <code>0.06</code> or <code>0.08</code>), "
        "or press Reset to use automatic provider pricing.",
        base_cost_kb(override is not None),
    )


@router.callback_query(Adm.filter(F.action == "basecost_auto"))
async def basecost_reset(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.clear()
    await queries.set_base_cost_override(db, None)
    await cb.answer("Reset to Auto ✅")
    logger.info("Admin %s reset base cost to auto", cb.from_user.id)
    await safe_edit(
        cb.message,
        "✅ Base cost is now back to <b>automatic</b> live provider pricing.",
        await _panel_kb(db),
    )


@router.message(BaseCostSG.value)
async def basecost_value(message: Message, state: FSMContext, db: Database) -> None:
    raw = (message.text or "").strip().replace(",", ".").lstrip("$")
    if raw.lower() in {"auto", "reset", "0"}:
        await queries.set_base_cost_override(db, None)
        await state.clear()
        await message.answer("✅ Base cost reset to <b>automatic</b>.", reply_markup=await _panel_kb(db))
        return
    try:
        val = Decimal(raw)
    except InvalidOperation:
        val = Decimal(-1)
    if not val.is_finite() or not Decimal("0.001") <= val <= Decimal("1000"):
        await message.answer("❌ Send a valid USD cost between 0.001 and 1000 (or <code>auto</code>).", reply_markup=cancel_admin())
        return
    await queries.set_base_cost_override(db, val)
    await state.clear()
    logger.info("Admin %s set base cost override to %s USD", message.from_user.id, val)
    await message.answer(
        f"✅ API base cost override set to <b>{format(val.normalize(), 'f')} USD</b> / IP.\n"
        "Customer prices now use <code>Base Cost × Markup%</code> immediately.",
        reply_markup=await _panel_kb(db),
    )


async def _render_ai_control(db: Database, config: Config, ai_matcher: AiMatcher) -> tuple[str, object]:
    ai_flag = await queries.is_ai_enabled(db)
    last_raw = await queries.get_setting(db, "last_catalog_sync_summary")
    last = {}
    if last_raw:
        try:
            last = json.loads(last_raw)
        except ValueError:
            last = {}
    if not ai_matcher.enabled:
        status = "⚪ Not configured (set AI_GATEWAY_* secrets)"
    elif ai_flag:
        status = "🟢 Active"
    else:
        status = "⏸ Paused by admin"
    lines = [
        "🤖 <b>AI Smart Matcher & Sync Control</b>",
        "",
        f"AI Gateway: {status}",
        "Auto-sync schedule: <b>Every startup (~5h45m, ~4x/day)</b>",
    ]
    if last.get("synced_at"):
        lines.append(f"Last sync: {fmt_dt(last['synced_at'], config.timezone)}")
        us_badge = "✅ Available" if last.get("us_available", True) else "❌ Unavailable"
        lines.append(f"Last quota: <b>{last.get('quota', '?')} IPs</b> · 🇺🇸 USA: <b>{us_badge}</b>")
        if last.get("ai_summary"):
            lines.append(f"Last AI note: {h(last['ai_summary'])}")
        if last.get("recommended_us_states"):
            lines.append(f"Suggested US states: <code>{', '.join(last['recommended_us_states'])}</code>")
    return "\n".join(lines), ai_control_kb(ai_flag)


@router.callback_query(Adm.filter(F.action == "aictrl"))
async def ai_control_view(cb: CallbackQuery, db: Database, config: Config, ai_matcher: AiMatcher) -> None:
    await cb.answer()
    text, kb = await _render_ai_control(db, config, ai_matcher)
    await safe_edit(cb.message, text, kb)


@router.callback_query(Adm.filter(F.action == "aitoggle"))
async def ai_control_toggle(cb: CallbackQuery, db: Database, config: Config, ai_matcher: AiMatcher) -> None:
    new_val = not await queries.is_ai_enabled(db)
    await queries.set_ai_enabled(db, new_val)
    await cb.answer("AI enabled 🟢" if new_val else "AI paused 🔴")
    logger.info("Admin %s set ai_enabled=%s", cb.from_user.id, new_val)
    text, kb = await _render_ai_control(db, config, ai_matcher)
    await safe_edit(cb.message, text, kb)


@router.callback_query(Adm.filter(F.action == "aitest"))
async def ai_control_test(cb: CallbackQuery, db: Database, config: Config, ai_matcher: AiMatcher) -> None:
    await cb.answer("Testing AI Gateway…")
    await safe_edit(cb.message, "🧪 Pinging AI Gateway…")
    ok, msg = await ai_matcher.ping()
    text, kb = await _render_ai_control(db, config, ai_matcher)
    badge = "✅ <b>AI Gateway test passed</b>" if ok else f"❌ <b>AI Gateway test failed</b>: <code>{h(msg)}</code>"
    await safe_edit(cb.message, badge + "\n\n" + text, kb)


_PG_MODE_DESC = {
    "balanced": (
        "🟢 <b>Balanced (Fraud ≤20% Target)</b>\n"
        "• Blocks: <code>socks5://</code>, 407, dead, local IP/DNS/EDNS leak, wrong country, DNS country mismatch.\n"
        "• Allows: US residential IPs using US public/carrier DNS (normal home behavior)."
    ),
    "low": (
        "🟡 <b>Low (Zero Local Leak Only)</b>\n"
        "• Blocks: <code>socks5://</code>, 407, dead, local IP/DNS/EDNS leak, wrong exit country.\n"
        "• Allows: Anycast/cross-region residential DNS."
    ),
    "strict": (
        "🔒 <b>Strict (100% Hoster Match)</b>\n"
        "• Fail-closed on all DNS/EDNS hoster mismatches and unverified probes."
    ),
}


async def _render_proxy_guard(db: Database, checker: ProxyChecker) -> tuple[str, object]:
    mode = await queries.get_proxy_guard_mode(db, default=checker.mode)
    text = (
        "🛡️ <b>Proxy Guard Pre-Delivery Gate</b>\n\n"
        f"Pre-delivery check: <b>{'🟢 Enabled' if checker.enabled else '🔴 Disabled'}</b>\n"
        f"Active policy: {_PG_MODE_DESC[mode]}\n\n"
        f"DNS probes per order: <b>{checker.dns_probes}</b>\n"
        "Protocol enforcement: <code>socks5h://</code> / <code>http://</code> only (<code>socks5://</code> hard-blocked)"
    )
    return text, proxy_guard_kb(mode)


@router.callback_query(Adm.filter(F.action == "pguard"))
async def proxy_guard_view(cb: CallbackQuery, db: Database, checker: ProxyChecker) -> None:
    await cb.answer()
    text, kb = await _render_proxy_guard(db, checker)
    await safe_edit(cb.message, text, kb)


@router.callback_query(Adm.filter(F.action.in_({"pg_balanced", "pg_low", "pg_strict"})))
async def proxy_guard_set_mode(
    cb: CallbackQuery, callback_data: Adm, db: Database, checker: ProxyChecker
) -> None:
    new_mode = callback_data.action.replace("pg_", "")
    await queries.set_proxy_guard_mode(db, new_mode)
    await cb.answer(f"Mode set: {new_mode} ✅")
    logger.info("Admin %s set proxy_guard_mode=%s", cb.from_user.id, new_mode)
    text, kb = await _render_proxy_guard(db, checker)
    await safe_edit(cb.message, text, kb)


@router.callback_query(Adm.filter(F.action == "pgtest"))
async def proxy_guard_test_start(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    await state.set_state(ProxyGuardTestSG.line)
    await safe_edit(
        cb.message,
        "🧪 <b>Proxy Guard Live Test</b>\n\n"
        "Send a proxy line (<code>host:port:user:pass</code> or <code>socks5h://user:pass@host:port</code>).\n"
        "Your message will be deleted immediately and credentials are never logged.",
        cancel_admin(),
    )


@router.message(ProxyGuardTestSG.line)
async def proxy_guard_test_run(
    message: Message, state: FSMContext, db: Database, checker: ProxyChecker
) -> None:
    raw = (message.text or "").strip()
    try:
        await message.delete()  # never leave proxy credentials in chat
    except Exception:  # noqa: BLE001
        pass
    await state.clear()
    if not raw or len(raw) > 400:
        await message.answer("❌ Invalid proxy line.", reply_markup=back_to_panel())
        return
    wait_msg = await message.answer("🛡️ Running Proxy Guard live verification & DNS leak check…")
    mode = await queries.get_proxy_guard_mode(db, default=checker.mode)
    rep = await checker.verify_raw_line(raw, mode=mode)
    verdict = "✅ <b>ALLOW (Passed)</b>" if rep.ok else "🚫 <b>BLOCK (Failed)</b>"
    lines = [
        f"🛡️ <b>Proxy Guard Report</b> ({h(mode)}) — {verdict}",
        f"Protocol: <code>{h(rep.scheme)}</code> · Latency: {rep.latency_ms} ms",
        f"Exit IP: <code>{h(rep.exit_ip_redacted or '-')}</code> · Country: <b>{h(rep.exit_country or '-')}</b>",
    ]
    if rep.exit_isp or rep.exit_asn:
        lines.append(f"ISP/ASN: {h(rep.exit_isp or '-')} (AS{rep.exit_asn or '?'})")
    lines.append(f"DNS Gate: <b>{h(rep.dns_action)}</b>")
    if rep.block_reasons:
        lines.append(f"Blocked by: <code>{h(', '.join(rep.block_reasons))}</code>")
    if rep.soft_warnings:
        lines.append(f"Soft notes (allowed in {h(mode)}): <code>{h(', '.join(rep.soft_warnings))}</code>")
    if rep.troubleshooting and not rep.ok:
        lines.append("\n💡 " + h(rep.troubleshooting[0]))
    await safe_edit(wait_msg, "\n".join(lines), proxy_guard_kb(mode))


@router.callback_query(Adm.filter(F.action == "orders"))
async def recent_orders_view(cb: CallbackQuery, db: Database, config: Config) -> None:
    await cb.answer()
    rows = await queries.recent_orders(db, limit=15)
    cur = config.currency
    if not rows:
        await safe_edit(cb.message, "📋 <b>Recent orders</b>\n\n— no orders yet —", back_to_panel())
        return
    lines = ["📋 <b>Recent orders (last 15)</b>", ""]
    for r in rows:
        who = f"@{h(r['username'])}" if r.get("username") else f"<code>{r['tg_id']}</code>"
        tag = "⚡" if r.get("source") == "api" else "📦"
        profit_str = ""
        if r.get("cost") is not None:
            profit_str = f" · +<b>{fmt_money(int(r['price']) - int(r['cost']), cur)}</b>"
        lines.append(
            f"{tag} <b>#{r['id']}</b> {h(r['name'])} ({h(r['country'])})\n"
            f"   {who} · {fmt_money(r['price'], cur)}{profit_str} · {fmt_dt(r['created_at'], config.timezone)}"
        )
    await safe_edit(cb.message, "\n".join(lines)[:4000], back_to_panel())


@router.callback_query(Adm.filter(F.action == "cleandead"))
async def clean_dead_view(cb: CallbackQuery, db: Database) -> None:
    await cb.answer()
    count = await queries.dead_proxies_count(db)
    text = (
        f"🧹 <b>Clean dead stock</b>\n\n"
        f"Dead unreferenced proxies in database: <b>{count}</b>\n"
        "Deleting them keeps your database compact without affecting any past orders."
    )
    await safe_edit(cb.message, text, clean_dead_kb(count))


@router.callback_query(Adm.filter(F.action == "cleandead_go"))
async def clean_dead_exec(cb: CallbackQuery, db: Database) -> None:
    removed = await queries.clean_dead_proxies(db)
    await cb.answer(f"Deleted {removed} ✅")
    logger.info("Admin %s cleaned %s dead proxies", cb.from_user.id, removed)
    await safe_edit(cb.message, f"✅ Removed <b>{removed}</b> dead proxies.", back_to_panel())


@router.callback_query(Adm.filter(F.action == "maint"))
async def maintenance_toggle(cb: CallbackQuery, db: Database) -> None:
    new_val = not await queries.is_maintenance(db)
    await queries.set_maintenance(db, new_val)
    await cb.answer("Maintenance ON 🚧" if new_val else "Shop LIVE 🟢")
    logger.info("Admin %s set maintenance_mode=%s", cb.from_user.id, new_val)
    status = "🚧 <b>Maintenance mode is ON</b> (customers see a maintenance notice; admins still have full access)." if new_val else "🟢 <b>Shop is LIVE</b> (customers can browse and buy normally)."
    await safe_edit(cb.message, f"{PANEL_TEXT}\n\n{status}", await _panel_kb(db))


@router.callback_query(Adm.filter(F.action == "backup"))
async def backup_db(cb: CallbackQuery, config: Config) -> None:
    await cb.answer("Preparing backup…")
    src = Path(config.db_path)
    if not src.exists():
        await safe_edit(cb.message, "❌ Database file not found.", back_to_panel())
        return
    stamp = utcnow().strftime("%Y%m%d_%H%M")
    tmp_dir = Path(tempfile.mkdtemp(prefix="dbbak_"))
    dst = tmp_dir / f"shop_backup_{stamp}.db"
    try:
        # Consistent online SQLite backup copy (safe with WAL mode)
        with sqlite3.connect(str(src)) as s_conn, sqlite3.connect(str(dst)) as d_conn:
            s_conn.backup(d_conn)
        await cb.message.answer_document(
            FSInputFile(str(dst), filename=dst.name),
            caption=f"💾 Database backup ({stamp} UTC). Keep this file private.",
        )
        logger.info("Admin %s exported DB backup", cb.from_user.id)
    except Exception as exc:
        logger.exception("DB backup failed")
        await cb.message.answer(f"❌ Backup failed: <code>{h(repr(exc))}</code>", reply_markup=back_to_panel())
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ================= broadcast =================
@router.callback_query(Adm.filter(F.action == "broadcast"))
async def broadcast_start(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    await state.set_state(BroadcastSG.message)
    await safe_edit(cb.message, "📣 Send the message to broadcast (text, photo, video, etc.):", cancel_admin())


@router.message(BroadcastSG.message)
async def broadcast_preview(message: Message, state: FSMContext, db: Database) -> None:
    targets = await queries.broadcast_targets(db)
    await state.update_data(chat_id=message.chat.id, message_id=message.message_id)
    await state.set_state(BroadcastSG.confirm)
    await message.answer(f"Send this message to <b>{len(targets)}</b> users?", reply_markup=broadcast_confirm_kb())


@router.callback_query(BroadcastSG.confirm, Bcast.filter())
async def broadcast_confirm(cb: CallbackQuery, callback_data: Bcast, state: FSMContext, bot: Bot, db: Database) -> None:
    data = await state.get_data()
    await state.clear()
    if callback_data.action != "send":
        await cb.answer("Cancelled")
        await safe_edit(cb.message, PANEL_TEXT, await _panel_kb(db))
        return
    await cb.answer("Started")
    targets = await queries.broadcast_targets(db)
    await safe_edit(cb.message, f"📣 Broadcasting to {len(targets)} users… you'll get a report when done.")
    task = asyncio.create_task(
        _run_broadcast(bot, cb.from_user.id, targets, data["chat_id"], data["message_id"])
    )
    _background.add(task)
    task.add_done_callback(_background.discard)


async def _run_broadcast(bot: Bot, admin_id: int, targets: list[int], from_chat: int, msg_id: int) -> None:
    sent = failed = 0
    for uid in targets:
        for _ in range(2):
            try:
                await bot.copy_message(uid, from_chat, msg_id)
                sent += 1
                break
            except TelegramRetryAfter as exc:
                await asyncio.sleep(exc.retry_after + 1)
            except TelegramForbiddenError:
                failed += 1
                break
            except Exception as exc:
                logger.info("Broadcast to %s failed: %r", uid, exc)
                failed += 1
                break
        await asyncio.sleep(0.05)  # ~20 msg/s, under Telegram's 30/s limit
    logger.info("Broadcast done: sent=%s failed=%s", sent, failed)
    await safe_send(bot, admin_id, f"📣 Broadcast finished.\n✅ Sent: {sent}\n❌ Failed: {failed}")


# ================= users: ban / balance =================
def _user_text(u: dict, config: Config) -> str:
    who = f"@{h(u['username'])}" if u.get("username") else "no username"
    return (
        f"👤 <b>User</b> <code>{u['tg_id']}</code> ({who})\n"
        f"💰 Balance: <b>{fmt_money(u['balance'], config.currency)}</b>\n"
        f"Status: {'🚫 banned' if u['is_banned'] else '✅ active'}\n"
        f"Joined: {fmt_dt(u['created_at'], config.timezone)}"
    )


@router.callback_query(Adm.filter(F.action == "users"))
async def users_start(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    await state.set_state(UserLookupSG.query)
    await safe_edit(cb.message, "👤 Send the user's Telegram ID or @username:", cancel_admin())


@router.message(UserLookupSG.query)
async def users_lookup(message: Message, state: FSMContext, db: Database, config: Config) -> None:
    u = await queries.find_user(db, message.text or "")
    if not u:
        await message.answer("❌ User not found (they must have started the bot). Try again:", reply_markup=cancel_admin())
        return
    await state.clear()
    await message.answer(_user_text(u, config), reply_markup=user_card_kb(u))


@router.callback_query(UserAct.filter(F.action.in_({"ban", "unban"})))
async def users_ban(cb: CallbackQuery, callback_data: UserAct, db: Database, config: Config) -> None:
    if callback_data.tg_id in config.admin_ids:
        await cb.answer("You can't ban an admin.", show_alert=True)
        return
    await queries.set_ban(db, callback_data.tg_id, callback_data.action == "ban")
    logger.info("Admin %s %sned user %s", cb.from_user.id, callback_data.action, callback_data.tg_id)
    u = await queries.get_user_by_tg(db, callback_data.tg_id)
    await cb.answer("Banned 🚫" if callback_data.action == "ban" else "Unbanned ✅")
    if u:
        await safe_edit(cb.message, _user_text(u, config), user_card_kb(u))


@router.callback_query(UserAct.filter(F.action.in_({"add", "sub"})))
async def balance_start(cb: CallbackQuery, callback_data: UserAct, state: FSMContext, config: Config) -> None:
    await cb.answer()
    await state.set_state(BalanceSG.amount)
    await state.update_data(tg_id=callback_data.tg_id, sign=1 if callback_data.action == "add" else -1)
    verb = "add to" if callback_data.action == "add" else "remove from"
    await cb.message.answer(
        f"💵 Amount to {verb} <code>{callback_data.tg_id}</code> ({config.currency}):",
        reply_markup=cancel_admin(),
    )


@router.message(BalanceSG.amount)
async def balance_amount(message: Message, state: FSMContext, bot: Bot, db: Database, config: Config) -> None:
    amount = parse_money(message.text)
    if amount is None:
        await message.answer("❌ Invalid amount.", reply_markup=cancel_admin())
        return
    d = await state.get_data()
    await state.clear()
    delta = amount * d["sign"]
    new_balance = await queries.adjust_balance(db, d["tg_id"], delta)
    if new_balance is None:
        await message.answer("❌ Not possible: user not found or balance would go negative.", reply_markup=await _panel_kb(db))
        return
    logger.info("Admin %s adjusted balance of %s by %s", message.from_user.id, d["tg_id"], delta)
    u = await queries.get_user_by_tg(db, d["tg_id"])
    signed = ("+" if delta > 0 else "") + fmt_money(delta, config.currency)
    await message.answer(f"✅ Balance adjusted by {signed}.\n\n" + _user_text(u, config), reply_markup=user_card_kb(u))
    await safe_send(
        bot,
        d["tg_id"],
        t(u["lang"], "balance_adjusted", delta=signed, balance=fmt_money(new_balance, config.currency)),
    )
