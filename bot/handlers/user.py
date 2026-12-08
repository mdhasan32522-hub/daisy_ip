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
from bot.keyboards.callbacks import (
    BuyConfirm,
    BuyCountry,
    BuyProduct,
    BuyProxy,
    BuyProxyPage,
    DepMethod,
    Menu,
    SmartQuick,
)
from bot.keyboards.user import (
    cancel_kb,
    confirm_kb,
    countries_kb,
    home_kb,
    main_menu,
    masked_ips_kb,
    methods_kb,
    products_kb,
    smart_exact_kb,
    smart_finder_kb,
    smart_no_match_kb,
    suggested_products_kb,
)
from bot.services.ai_matcher import AiMatcher
from bot.services.notify import notify_admins
from bot.services.provider import ProviderClient, normalize_country_code, normalize_state_code
from bot.services.proxy_checker import ProxyChecker
from bot.services.purchase import PurchaseError, purchase_proxy
from bot.services.purchase_api import PriceChanged, list_price, purchase_api_proxy
from bot.states import DepositSG, SmartFindSG
from bot.utils import fmt_dt, fmt_money, h, mask_ip, now_db, parse_money, proxy_http_url, proxy_line, proxy_url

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


# ---------------- catalog helper (for AI matching / alternatives) ----------------
async def _hydrate_catalog(db: Database, provider: ProviderClient) -> tuple[list[dict], list[dict]]:
    """Return active shop products with live API prices and provider live location inventory."""
    products = await queries.active_products(db)
    live_locs = await provider.locations() if provider.enabled else []
    api_products = [p for p in products if p.get("source") == "api"]
    if api_products:
        prices = await asyncio.gather(*(list_price(db, provider, p) for p in api_products))
        loc_map = {loc["code"]: {s["code"] for s in (loc.get("states") or [])} for loc in live_locs}
        for p, price in zip(api_products, prices):
            p["price"] = price or 0
            avail = bool(price)
            if avail and loc_map:
                cc = normalize_country_code(str(p.get("country") or ""))
                sc = normalize_state_code(str(p.get("region") or ""))
                if cc not in loc_map:
                    avail = False
                elif sc and loc_map[cc] and sc not in loc_map[cc]:
                    avail = False
            p["stock"] = 1 if avail else 0
    return products, live_locs


def _product_card_text(
    p: dict, db_user: dict, lang: str, currency: str, *, selected_masked_ip: str = ""
) -> tuple[str, bool]:
    """Render product details card (API or Stock) and whether user can buy it."""
    if p.get("source") == "api":
        country_disp = f"{p['country']} ({p['region']})" if p.get("region") else str(p["country"])
        text = t(
            lang,
            "product_details_api",
            name=h(p["name"]),
            country=h(country_disp),
            hours=p.get("duration_hours") or 24,
            price=fmt_money(p["price"], currency),
            balance=fmt_money(db_user["balance"], currency),
        ) + "\n" + t(lang, "api_fresh_ip_line")
        can_buy = db_user["balance"] >= p["price"]
        if not can_buy:
            text += "\n\n" + t(lang, "insufficient")
        return text, can_buy
    text = t(
        lang,
        "product_details",
        name=h(p["name"]),
        country=h(p["country"]),
        type=t(lang, f"type_{p['type']}"),
        days=p["duration_days"],
        price=fmt_money(p["price"], currency),
        stock=p["stock"],
        balance=fmt_money(db_user["balance"], currency),
    )
    if selected_masked_ip:
        text += "\n" + t(lang, "selected_ip_line", masked=h(selected_masked_ip))
    if p["stock"] <= 0:
        text += "\n\n" + t(lang, "out_of_stock")
    elif db_user["balance"] < p["price"]:
        text += "\n\n" + t(lang, "insufficient")
    can_buy = p["stock"] > 0 and db_user["balance"] >= p["price"]
    return text, can_buy


def _build_quick_chips(products: list[dict]) -> list[tuple[str, str]]:
    """Build up to 6 compact quick-filter buttons from active products."""
    seen: set[str] = set()
    chips: list[tuple[str, str]] = []
    for p in products:
        cc = normalize_country_code(str(p.get("country") or "")) or str(p.get("country") or "")
        st = normalize_state_code(str(p.get("region") or ""))
        if st:
            key = f"{cc} {st}"
            label = f"⚡ {cc} · {st}"
        else:
            key = cc
            label = f"🌍 {p['country']}"
        if not key or key in seen:
            continue
        seen.add(key)
        chips.append((label[:28], key[:24]))
        if len(chips) >= 6:
            break
    return chips


def _local_text_match(query: str, catalog: list[dict]) -> tuple[int | None, list[int]]:
    """Deterministic fallback when AI Gateway is disabled or times out."""
    q = query.strip().upper()
    if not q:
        return None, []
    avail = [
        p
        for p in catalog
        if int(p.get("stock") or 0) > 0 and normalize_country_code(str(p.get("country") or "")) == "US"
    ]
    if not avail:
        return None, []
    tokens = {tok for tok in re.split(r"[^A-Z0-9]+", q) if tok}
    q_cc = normalize_country_code(query)
    exact: int | None = None
    scored: list[tuple[int, int]] = []
    for p in avail:
        pid = int(p["id"])
        cc = normalize_country_code(str(p.get("country") or ""))
        st = normalize_state_code(str(p.get("region") or ""))
        name_up = str(p.get("name") or "").upper()
        score = 0
        if q_cc and cc == q_cc:
            score += 4
            if st and st in tokens:
                score += 6
                exact = pid
            elif not st and len(tokens) <= 2:
                score += 3
                if exact is None:
                    exact = pid
        if st and st in tokens:
            score += 3
        if any(tok in name_up for tok in tokens if len(tok) >= 2):
            score += 2
        if score > 0:
            scored.append((score, pid))
    scored.sort(key=lambda x: (-x[0], x[1]))
    sugg = [pid for _, pid in scored if pid != exact][:3]
    return exact, sugg


async def _run_smart_search(
    target_msg: Message,
    query_text: str,
    state: FSMContext,
    db: Database,
    db_user: dict,
    lang: str,
    config: Config,
    provider: ProviderClient,
    ai_matcher: AiMatcher,
    *,
    explicit_mode: bool,
) -> bool:
    """Execute Smart Proxy Finder search and render Exact Match / AI Alternatives / No Match card.
    Returns True if handled as a proxy request, False if caller should fall back to main menu."""
    catalog, live_locs = await _hydrate_catalog(db, provider)
    by_id = {int(p["id"]): p for p in catalog}

    suggestion = None
    if ai_matcher.enabled and await queries.is_ai_enabled(db):
        suggestion = await ai_matcher.match_user_request(
            query_text, catalog, live_locs, lang, config.currency
        )

    if suggestion is not None and not suggestion.is_proxy_request and not explicit_mode:
        return False

    exact_id: int | None = suggestion.exact_product_id if suggestion else None
    sugg_ids: list[int] = list(suggestion.suggested_product_ids) if suggestion else []
    reason = suggestion.reason if suggestion else ""

    if exact_id is None and not sugg_ids:
        exact_id, sugg_ids = _local_text_match(query_text, catalog)

    if exact_id and exact_id in by_id:
        await state.clear()
        p = by_id[exact_id]
        details, can_buy = _product_card_text(p, db_user, lang, config.currency)
        await safe_edit(
            target_msg,
            t(lang, "ai_exact_found") + "\n\n" + details,
            smart_exact_kb(lang, p, can_buy, config.currency),
        )
        return True

    alt_products = [by_id[pid] for pid in sugg_ids if pid in by_id]
    if alt_products:
        await state.clear()
        note = h(reason) if reason else ""
        await safe_edit(
            target_msg,
            t(lang, "ai_smart_suggestions", note=note),
            suggested_products_kb(lang, alt_products, config.currency),
        )
        return True

    if explicit_mode:
        await safe_edit(
            target_msg,
            t(lang, "ai_no_match", query=h(query_text[:60])),
            smart_no_match_kb(lang),
        )
        return True
    return False


# ---------------- buy flow ----------------
@router.callback_query(Menu.filter(F.action == "buy"))
async def cb_buy(cb: CallbackQuery, state: FSMContext, db: Database, lang: str, ai_matcher: AiMatcher) -> None:
    await state.clear()
    await cb.answer()
    countries = await queries.active_countries(db)
    if not countries:
        await safe_edit(cb.message, t(lang, "no_products"), home_kb(lang))
        return
    await safe_edit(
        cb.message,
        t(lang, "choose_country"),
        countries_kb(lang, countries, smart_enabled=ai_matcher.enabled and await queries.is_ai_enabled(db)),
    )


@router.callback_query(Menu.filter(F.action == "smart"))
async def cb_smart(cb: CallbackQuery, state: FSMContext, db: Database, lang: str) -> None:
    await cb.answer()
    await state.set_state(SmartFindSG.query)
    products = await queries.active_products(db)
    chips = _build_quick_chips(products)
    prompt_key = "smart_find_prompt" if chips else "smart_find_no_quick"
    await safe_edit(cb.message, t(lang, prompt_key), smart_finder_kb(lang, chips))


@router.callback_query(SmartQuick.filter())
async def cb_smart_quick(
    cb: CallbackQuery,
    callback_data: SmartQuick,
    state: FSMContext,
    db: Database,
    db_user: dict,
    lang: str,
    config: Config,
    provider: ProviderClient,
    ai_matcher: AiMatcher,
) -> None:
    await cb.answer()
    query = callback_data.query.strip()
    await safe_edit(cb.message, t(lang, "ai_searching", query=h(query)))
    await _run_smart_search(
        cb.message, query, state, db, db_user, lang, config, provider, ai_matcher, explicit_mode=True
    )


@router.message(SmartFindSG.query)
async def msg_smart_query(
    message: Message,
    state: FSMContext,
    db: Database,
    db_user: dict,
    lang: str,
    config: Config,
    provider: ProviderClient,
    ai_matcher: AiMatcher,
) -> None:
    query = (message.text or "").strip()
    if not query or len(query) > 300:
        await message.answer(t(lang, "smart_find_no_quick"), reply_markup=cancel_kb(lang))
        return
    wait_msg = await message.answer(t(lang, "ai_searching", query=h(query[:60])))
    await _run_smart_search(
        wait_msg, query, state, db, db_user, lang, config, provider, ai_matcher, explicit_mode=True
    )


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


_MASKED_PAGE_SIZE = 8


async def _show_masked_ip_list(
    msg: Message, db: Database, p: dict, page: int, lang: str, config: Config
) -> None:
    page = max(0, int(page))
    proxies, total = await queries.available_proxies(
        db, int(p["id"]), limit=_MASKED_PAGE_SIZE, offset=page * _MASKED_PAGE_SIZE
    )
    pages = max(1, -(-total // _MASKED_PAGE_SIZE))
    if page >= pages:
        page = pages - 1
        proxies, total = await queries.available_proxies(
            db, int(p["id"]), limit=_MASKED_PAGE_SIZE, offset=page * _MASKED_PAGE_SIZE
        )
    text = t(
        lang,
        "choose_masked_ip",
        name=h(p["name"]),
        country=h(p["country"]),
        price=fmt_money(p["price"], config.currency),
        total=total,
        page=page + 1,
        pages=pages,
    )
    await safe_edit(msg, text, masked_ips_kb(lang, p, proxies, page, total, _MASKED_PAGE_SIZE))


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
    if p["stock"] <= 0:
        await safe_edit(cb.message, t(lang, "out_of_stock"), home_kb(lang))
        return
    if p["source"] == "api":
        price = await list_price(db, provider, p)
        if not price:
            await safe_edit(cb.message, t(lang, "product_unavailable"), home_kb(lang))
            return
        p["price"] = price
        text, can_buy = _product_card_text(p, db_user, lang, config.currency)
        await safe_edit(cb.message, text, confirm_kb(lang, p, can_buy))
        return
    if p["stock"] > 0:
        await _show_masked_ip_list(cb.message, db, p, 0, lang, config)
        return
    text, can_buy = _product_card_text(p, db_user, lang, config.currency)
    await safe_edit(cb.message, text, confirm_kb(lang, p, can_buy))


@router.callback_query(BuyProxyPage.filter())
async def cb_proxy_page(
    cb: CallbackQuery, callback_data: BuyProxyPage, db: Database, lang: str, config: Config
) -> None:
    await cb.answer()
    p = await queries.get_product(db, callback_data.product_id)
    if not p or not p["is_active"] or p["stock"] <= 0:
        await safe_edit(cb.message, t(lang, "out_of_stock"), home_kb(lang))
        return
    await _show_masked_ip_list(cb.message, db, p, callback_data.page, lang, config)


@router.callback_query(BuyProxy.filter())
async def cb_buy_proxy(
    cb: CallbackQuery,
    callback_data: BuyProxy,
    db: Database,
    db_user: dict,
    lang: str,
    config: Config,
) -> None:
    await cb.answer()
    p = await queries.get_product(db, callback_data.product_id)
    if not p or not p["is_active"]:
        await safe_edit(cb.message, t(lang, "product_unavailable"), home_kb(lang))
        return
    if p["stock"] <= 0:
        await safe_edit(cb.message, t(lang, "out_of_stock"), home_kb(lang))
        return
    masked = ""
    chosen_id = int(callback_data.proxy_id)
    if chosen_id:
        prx = await queries.get_available_proxy(db, int(p["id"]), chosen_id)
        if prx is None:
            await _show_masked_ip_list(cb.message, db, p, 0, lang, config)
            return
        masked = mask_ip(prx["host"])
    text, can_buy = _product_card_text(p, db_user, lang, config.currency, selected_masked_ip=masked)
    await safe_edit(cb.message, text, confirm_kb(lang, p, can_buy, proxy_id=chosen_id))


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
    ai_matcher: AiMatcher,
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
                    db,
                    checker,
                    db_user["id"],
                    callback_data.product_id,
                    config.max_proxy_checks,
                    preferred_proxy_id=callback_data.proxy_id or None,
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
            if err.suggest_alternatives and product:
                catalog, live_locs = await _hydrate_catalog(db, provider)
                ai_on = ai_matcher.enabled and await queries.is_ai_enabled(db)
                if ai_on:
                    suggestion = await ai_matcher.suggest_alternatives(
                        product, catalog, live_locs, lang, config.currency
                    )
                else:
                    from bot.services.ai_matcher import AiSuggestion, _deterministic_alternatives
                    suggestion = AiSuggestion(
                        suggested_product_ids=_deterministic_alternatives(product, catalog, limit=3)
                    )
                by_id = {int(p["id"]): p for p in catalog}
                alt_products = [by_id[pid] for pid in suggestion.suggested_product_ids if pid in by_id]
                if alt_products:
                    note = f"\n{h(suggestion.reason)}" if suggestion.reason else ""
                    await safe_edit(
                        cb.message,
                        t(lang, "ai_alternatives_header", note=note),
                        suggested_products_kb(lang, alt_products, config.currency),
                    )
                else:
                    await safe_edit(cb.message, t(lang, err.code), home_kb(lang))
            else:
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
            guard=h(res.guard.summary_badge()),
            line=h(proxy_line(res.proxy)),
            url=h(proxy_url(res.proxy, scheme="socks5h")),
            http_url=h(proxy_http_url(res.proxy)),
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
            prov_line = (
                f"Provider order: <code>{res.provider_order_id}</code>\n"
                if res.provider_order_id is not None
                else "Provider: Short-Term API (24h)\n"
            )
            sale += (
                f"{prov_line}"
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


# ---------------- smart finder / fallback ----------------
@router.message(StateFilter(None))
async def fallback(
    message: Message,
    state: FSMContext,
    db: Database,
    db_user: dict,
    lang: str,
    config: Config,
    provider: ProviderClient,
    ai_matcher: AiMatcher,
) -> None:
    text_in = (message.text or "").strip()
    if ai_matcher.enabled and await queries.is_ai_enabled(db) and 2 <= len(text_in) <= 300 and not text_in.startswith("/"):
        wait_msg = await message.answer(t(lang, "ai_searching", query=h(text_in[:60])))
        handled = await _run_smart_search(
            wait_msg, text_in, state, db, db_user, lang, config, provider, ai_matcher, explicit_mode=False
        )
        if handled:
            return
        await safe_edit(wait_msg, t(lang, "use_menu"), main_menu(lang))
        return

    await message.answer(t(lang, "use_menu"), reply_markup=main_menu(lang))
