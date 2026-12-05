"""User-facing handlers: menu, buying, balance, deposits, orders, support."""
from __future__ import annotations

import asyncio
import logging
import re

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.config import Config
from bot.db import queries
from bot.db.database import Database
from bot.handlers.common import safe_edit
from bot.i18n import t
from bot.keyboards.admin import deposit_kb
from bot.keyboards.callbacks import BuyConfirm, BuyCountry, BuyProduct, DepMethod, Menu
from bot.keyboards.user import (
    cancel_kb,
    confirm_kb,
    countries_kb,
    home_kb,
    main_menu,
    methods_kb,
    products_kb,
)
from bot.services.notify import notify_admins
from bot.services.provider import ProviderClient
from bot.services.proxy_checker import ProxyChecker
from bot.services.purchase import PurchaseError, purchase_proxy
from bot.services.purchase_api import PriceChanged, list_price, purchase_api_proxy
from bot.states import DepositSG
from bot.utils import fmt_dt, fmt_money, h, now_db, parse_money, proxy_line, proxy_url

logger = logging.getLogger(__name__)
router = Router(name="user")

TRX_RE = re.compile(r"^[A-Za-z0-9]{6,80}$")
METHOD_NAMES = {"bkash": "bKash", "nagad": "Nagad", "usdt": "USDT (TRC20)", "usdt_bep20": "USDT (BEP20)"}

_in_flight: set[int] = set()  # users with a purchase currently running


# ---------------- menu ----------------
@router.message(CommandStart())
@router.message(Command("menu"))
async def cmd_start(message: Message, state: FSMContext, lang: str) -> None:
    await state.clear()
    name = h(message.from_user.first_name if message.from_user else "")
    await message.answer(t(lang, "welcome", name=name), reply_markup=main_menu(lang))


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext, lang: str) -> None:
    await state.clear()
    await message.answer(t(lang, "cancelled"), reply_markup=main_menu(lang))


@router.callback_query(Menu.filter(F.action.in_({"home", "cancel"})))
async def cb_home(cb: CallbackQuery, state: FSMContext, lang: str) -> None:
    await state.clear()
    await cb.answer()
    await safe_edit(cb.message, t(lang, "main_menu"), main_menu(lang))


@router.callback_query(Menu.filter(F.action == "lang"))
async def cb_lang(cb: CallbackQuery, db: Database, lang: str) -> None:
    new_lang = "ru" if lang == "en" else "en"
    await queries.set_lang(db, cb.from_user.id, new_lang)
    await cb.answer(t(new_lang, "lang_changed"))
    await safe_edit(cb.message, t(new_lang, "main_menu"), main_menu(new_lang))


@router.callback_query(Menu.filter(F.action == "balance"))
async def cb_balance(cb: CallbackQuery, db_user: dict, lang: str, config: Config) -> None:
    await cb.answer()
    text = t(lang, "balance", balance=fmt_money(db_user["balance"], config.currency), tg_id=db_user["tg_id"])
    await safe_edit(cb.message, text, home_kb(lang))


@router.callback_query(Menu.filter(F.action == "support"))
async def cb_support(cb: CallbackQuery, lang: str, config: Config) -> None:
    await cb.answer()
    text = (
        t(lang, "support", username=h(config.support_username))
        if config.support_username
        else t(lang, "support_none")
    )
    await safe_edit(cb.message, text, home_kb(lang))


# ---------------- orders ----------------
@router.callback_query(Menu.filter(F.action == "orders"))
async def cb_orders(cb: CallbackQuery, db: Database, db_user: dict, lang: str, config: Config) -> None:
    await cb.answer()
    rows = await queries.active_orders(db, db_user["id"], now_db())
    if not rows:
        await safe_edit(cb.message, t(lang, "orders_empty"), home_kb(lang))
        return
    blocks = [
        t(
            lang,
            "order_item",
            order_id=r["order_id"],
            name=h(r["name"]),
            country=h(r["country"]),
            line=h(proxy_line(r)),
            url=h(proxy_url(r)),
            expires=fmt_dt(r["expires_at"], config.timezone),
        )
        for r in rows
    ]
    # Telegram limit is 4096 chars -> chunk
    chunks: list[str] = []
    current = t(lang, "orders_header")
    for block in blocks:
        if len(current) + len(block) + 2 > 3900:
            chunks.append(current)
            current = block
        else:
            current += "\n\n" + block
    chunks.append(current)
    await safe_edit(cb.message, chunks[0], home_kb(lang) if len(chunks) == 1 else None)
    for i, chunk in enumerate(chunks[1:], start=2):
        await cb.message.answer(chunk, reply_markup=home_kb(lang) if i == len(chunks) else None)


# ---------------- buy flow ----------------
@router.callback_query(Menu.filter(F.action == "buy"))
async def cb_buy(cb: CallbackQuery, db: Database, lang: str) -> None:
    await cb.answer()
    countries = await queries.active_countries(db)
    if not countries:
        await safe_edit(cb.message, t(lang, "no_products"), home_kb(lang))
        return
    await safe_edit(cb.message, t(lang, "choose_country"), countries_kb(lang, countries))


@router.callback_query(BuyCountry.filter())
async def cb_country(
    cb: CallbackQuery, callback_data: BuyCountry, db: Database, lang: str, config: Config, provider: ProviderClient
) -> None:
    await cb.answer()
    products = await queries.products_by_country(db, callback_data.country)
    api_products = [p for p in products if p["source"] == "api"]
    if api_products:
        # live price = provider price x markup (provider price cached 5 min). No price -> shown as unavailable.
        prices = await asyncio.gather(*(list_price(db, provider, p) for p in api_products))
        for p, price in zip(api_products, prices):
            p["price"] = price or 0
            p["stock"] = 1 if price else 0
        products.sort(key=lambda p: (p["price"] == 0, p["price"]))
    if not products or (api_products and not provider.enabled and len(api_products) == len(products)):
        await safe_edit(cb.message, t(lang, "no_products"), home_kb(lang))
        return
    await safe_edit(
        cb.message,
        t(lang, "choose_product", country=h(callback_data.country)),
        products_kb(lang, products, config.currency),
    )


@router.callback_query(BuyProduct.filter())
async def cb_product(
    cb: CallbackQuery,
    callback_data: BuyProduct,
    db: Database,
    db_user: dict,
    lang: str,
    config: Config,
    provider: ProviderClient,
) -> None:
    await cb.answer()
    p = await queries.get_product(db, callback_data.product_id)
    if not p or not p["is_active"]:
        await safe_edit(cb.message, t(lang, "product_unavailable"), home_kb(lang))
        return
    if p["source"] == "api":
        price = await list_price(db, provider, p)
        if not price:
            await safe_edit(cb.message, t(lang, "product_unavailable"), home_kb(lang))
            return
        p["price"] = price
        text = t(
            lang,
            "product_details_api",
            name=h(p["name"]),
            country=h(p["country"]),
            hours=p["duration_hours"],
            price=fmt_money(price, config.currency),
            balance=fmt_money(db_user["balance"], config.currency),
        )
        can_buy = db_user["balance"] >= price
        if not can_buy:
            text += "\n\n" + t(lang, "insufficient")
        await safe_edit(cb.message, text, confirm_kb(lang, p, can_buy))
        return
    text = t(
        lang,
        "product_details",
        name=h(p["name"]),
        country=h(p["country"]),
        type=t(lang, f"type_{p['type']}"),
        days=p["duration_days"],
        price=fmt_money(p["price"], config.currency),
        stock=p["stock"],
        balance=fmt_money(db_user["balance"], config.currency),
    )
    if p["stock"] <= 0:
        text += "\n\n" + t(lang, "out_of_stock")
    elif db_user["balance"] < p["price"]:
        text += "\n\n" + t(lang, "insufficient")
    can_buy = p["stock"] > 0 and db_user["balance"] >= p["price"]
    await safe_edit(cb.message, text, confirm_kb(lang, p, can_buy))


@router.callback_query(BuyConfirm.filter())
async def cb_confirm(
    cb: CallbackQuery,
    callback_data: BuyConfirm,
    bot: Bot,
    db: Database,
    db_user: dict,
    lang: str,
    config: Config,
    checker: ProxyChecker,
    provider: ProviderClient,
) -> None:
    uid = cb.from_user.id
    if uid in _in_flight:
        await cb.answer(t(lang, "processing"), show_alert=True)
        return
    _in_flight.add(uid)
    try:
        await cb.answer()
        await safe_edit(cb.message, t(lang, "checking"))
        product = await queries.get_product(db, callback_data.product_id)
        is_api = bool(product and product["source"] == "api")
        try:
            if is_api:
                res = await purchase_api_proxy(
                    db, provider, checker, db_user["id"], callback_data.product_id,
                    callback_data.max_price, config.max_proxy_checks,
                )
            else:
                res = await purchase_proxy(
                    db, checker, db_user["id"], callback_data.product_id, config.max_proxy_checks
                )
        except PriceChanged as pc:
            cur = config.currency
            text = t(
                lang, "price_changed", old=fmt_money(callback_data.max_price, cur), new=fmt_money(pc.new_price, cur)
            )
            fresh = await queries.get_user_by_tg(db, uid)
            can_buy = bool(fresh and fresh["balance"] >= pc.new_price)
            if not can_buy:
                text += "\n\n" + t(lang, "insufficient")
            await safe_edit(cb.message, text, confirm_kb(lang, {**product, "price": pc.new_price}, can_buy))
            return
        except PurchaseError as err:
            await safe_edit(cb.message, t(lang, err.code), home_kb(lang))
            if err.admin_msg:
                await notify_admins(bot, config.admin_ids, err.admin_msg)
            elif err.code == "refunded":
                p = await queries.get_product(db, callback_data.product_id)
                await notify_admins(
                    bot,
                    config.admin_ids,
                    f"⚠️ <b>Refund issued</b>: no working proxy for product #{callback_data.product_id} "
                    f"({h(p['name']) if p else '?'}). {err.dead_count} proxies marked dead. "
                    f"User <code>{uid}</code> was refunded. Upload fresh stock!",
                )
            return
        text = t(
            lang,
            "delivered",
            order_id=res.order_id,
            name=h(res.product["name"]),
            line=h(proxy_line(res.proxy)),
            url=h(proxy_url(res.proxy)),
            expires=fmt_dt(res.expires_at, config.timezone),
            balance=fmt_money(res.balance, config.currency),
        )
        await safe_edit(cb.message, text, home_kb(lang))

        cur = config.currency
        who = f"@{h(db_user['username'])}" if db_user.get("username") else "no username"
        sale = (
            f"🛒 <b>New sale — order #{res.order_id}</b>\n"
            f"Product: {h(res.product['name'])}\nUser: <code>{uid}</code> ({who})\n"
        )
        if is_api:
            sale += (
                f"Provider order: <code>{res.provider_order_id}</code>\n"
                f"Bought for: {fmt_money(res.cost, cur)}\nSold for: <b>{fmt_money(res.price, cur)}</b>\n"
                f"Profit: <b>{fmt_money(res.price - res.cost, cur)}</b>"
            )
        else:
            sale += f"Sold for: <b>{fmt_money(res.price, cur)}</b>"
        await notify_admins(bot, config.admin_ids, sale)
    finally:
        _in_flight.discard(uid)


# ---------------- add funds ----------------
@router.callback_query(Menu.filter(F.action == "funds"))
async def cb_funds(cb: CallbackQuery, state: FSMContext, lang: str, config: Config) -> None:
    await state.clear()
    await cb.answer()
    await safe_edit(cb.message, t(lang, "choose_method"), methods_kb(lang, config))


@router.callback_query(DepMethod.filter())
async def cb_method(cb: CallbackQuery, callback_data: DepMethod, state: FSMContext, lang: str, config: Config) -> None:
    method = callback_data.method
    target = config.payment_target(method)
    if method not in METHOD_NAMES or not target:
        await cb.answer(t(lang, "method_unavailable"), show_alert=True)
        return
    await cb.answer()
    await state.set_state(DepositSG.amount)
    await state.update_data(method=method)
    key = {"usdt": "pay_usdt", "usdt_bep20": "pay_usdt_bep20"}.get(method, "pay_mobile")
    text = t(lang, key, method=METHOD_NAMES[method], target=h(target), currency=config.currency)
    await safe_edit(cb.message, text, cancel_kb(lang))


@router.message(DepositSG.amount)
async def deposit_amount(message: Message, state: FSMContext, lang: str) -> None:
    amount = parse_money(message.text)
    if amount is None:
        await message.answer(t(lang, "bad_amount"), reply_markup=cancel_kb(lang))
        return
    await state.update_data(amount=amount)
    await state.set_state(DepositSG.trx)
    await message.answer(t(lang, "ask_trx"), reply_markup=cancel_kb(lang))


@router.message(DepositSG.trx)
async def deposit_trx(
    message: Message, state: FSMContext, bot: Bot, db: Database, db_user: dict, lang: str, config: Config
) -> None:
    trx = (message.text or "").strip()
    if not TRX_RE.match(trx):
        await message.answer(t(lang, "bad_trx"), reply_markup=cancel_kb(lang))
        return
    # bKash/Nagad TrxIDs are case-insensitive -> normalise; TRC20 hashes are hex -> lower is fine too
    trx = trx.upper()
    data = await state.get_data()
    method, amount = data.get("method"), data.get("amount")
    if method not in METHOD_NAMES or not amount:
        await state.clear()
        await message.answer(t(lang, "error_generic"), reply_markup=main_menu(lang))
        return
    try:
        dep_id = await queries.create_deposit(db, db_user["id"], method, int(amount), trx)
    except queries.DuplicateTrxError:
        await state.clear()
        logger.warning("Duplicate TrxID %s from user %s", trx, db_user["tg_id"])
        await message.answer(t(lang, "dup_trx"), reply_markup=main_menu(lang))
        return
    await state.clear()
    money = fmt_money(int(amount), config.currency)
    await message.answer(t(lang, "deposit_created", id=dep_id, amount=money, trx=h(trx)), reply_markup=home_kb(lang))

    who = f"@{h(db_user['username'])}" if db_user.get("username") else "no username"
    await notify_admins(
        bot,
        config.admin_ids,
        f"💳 <b>New deposit #{dep_id}</b>\n"
        f"User: <code>{db_user['tg_id']}</code> ({who})\n"
        f"Method: {METHOD_NAMES[method]}\nAmount: <b>{money}</b>\nTrxID: <code>{h(trx)}</code>",
        reply_markup=deposit_kb(dep_id),
    )


# ---------------- fallback ----------------
@router.message(StateFilter(None))
async def fallback(message: Message, lang: str) -> None:
    await message.answer(t(lang, "use_menu"), reply_markup=main_menu(lang))
