"""Admin panel (only ADMIN_IDS). English-only UI."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.config import Config
from bot.db import queries
from bot.db.database import Database
from bot.handlers.common import safe_edit
from bot.i18n import t
from bot.keyboards.admin import (
    admin_menu,
    back_to_panel,
    broadcast_confirm_kb,
    cancel_admin,
    deposit_kb,
    product_edit_kb,
    products_list_kb,
    type_kb,
    user_card_kb,
)
from bot.keyboards.callbacks import Adm, AdmProduct, AdmType, Bcast, DepAction, UserAct
from bot.middlewares import IsAdmin
from bot.services.notify import safe_send
from bot.states import (
    AddProductSG,
    BalanceSG,
    BroadcastSG,
    EditProductSG,
    RejectSG,
    UploadSG,
    UserLookupSG,
)
from bot.utils import (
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


# ================= panel / cancel =================
@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(PANEL_TEXT, reply_markup=admin_menu())


@router.message(Command("cancel"), ~StateFilter(None))  # only intercept when an admin is mid-flow
async def admin_cancel_cmd(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("✖️ Cancelled.\n\n" + PANEL_TEXT, reply_markup=admin_menu())


@router.callback_query(Adm.filter(F.action.in_({"panel", "cancel"})))
async def cb_panel(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await cb.answer()
    await safe_edit(cb.message, PANEL_TEXT, admin_menu())


# ================= add product =================
@router.callback_query(Adm.filter(F.action == "add"))
async def add_start(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    await state.set_state(AddProductSG.name)
    await safe_edit(cb.message, "➕ <b>New product</b>\n\nSend the product name (e.g. <i>USA Residential 30d</i>):", cancel_admin())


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
    await state.set_state(AddProductSG.ptype)
    await message.answer("🔧 Choose the proxy type:", reply_markup=type_kb())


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
        reply_markup=admin_menu(),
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


_EDIT_PROMPTS = {
    "price": ("price", "💵 Send the new price ({currency}):"),
    "duration": ("duration_days", "⏳ Send the new duration in days:"),
    "name": ("name", "📝 Send the new name (max 60 chars):"),
    "country": ("country", "🌍 Send the new country (max 20 chars):"),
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
        reply_markup=admin_menu(),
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
        await message.answer("Already processed by another admin.", reply_markup=admin_menu())
        return
    logger.info("Admin %s rejected deposit #%s", message.from_user.id, dep_id)
    await message.answer(f"❌ Deposit #{dep_id} rejected.", reply_markup=admin_menu())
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
        await safe_edit(cb.message, PANEL_TEXT, admin_menu())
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
        await message.answer("❌ Not possible: user not found or balance would go negative.", reply_markup=admin_menu())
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
