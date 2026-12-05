"""Purchase flow for API products (proxy bought live from the provider).

search -> first proxy under the score limit -> final price (provider /price with the real score
x markup) -> charge the customer -> /buy -> proxy check -> deliver.
A dead proxy is refunded at the provider (/auto_refund) and the next one is bought, up to
MAX_PROXY_CHECKS times. If everything fails the customer is refunded and the admin is told.
We never sell below the provider price.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from bot.db import queries
from bot.db.database import Database
from bot.services.proxy_checker import ProxyChecker
from bot.services.provider import ProviderClient, ProviderError
from bot.services.purchase import PurchaseError
from bot.utils import apply_markup, h, price_minor_up, to_db, utcnow

logger = logging.getLogger(__name__)


class PriceChanged(Exception):
    """The real price is higher than the price the customer accepted. Nothing was charged."""

    def __init__(self, new_price: int) -> None:
        super().__init__(new_price)
        self.new_price = new_price


@dataclass
class ApiPurchaseResult:
    order_id: int
    product: dict
    proxy: dict
    expires_at: str
    balance: int
    price: int
    cost: int
    provider_order_id: int


async def list_price(db: Database, provider: ProviderClient, product: dict) -> int | None:
    """Price shown in the shop: /price(hours, max score) x markup. None if the provider is unavailable."""
    if not provider.enabled:
        return None
    try:
        base = await provider.price(int(product["duration_hours"]), int(product["max_score"]))
    except ProviderError as exc:
        logger.warning("Price lookup failed for product %s: %s", product["id"], exc.msg)
        return None
    return apply_markup(base, await queries.get_markup(db))


async def _find(provider: ProviderClient, product: dict, tried: set[str]) -> tuple[dict, Decimal] | None:
    """First proxy (provider sorts best score first) under the score limit, with its provider price."""
    results = await provider.search(
        country=product["country"],
        region=product.get("region") or "",
        city=product.get("city") or "",
        isp=product.get("isp") or "",
        limit=20,
    )
    for r in results:
        score = r.get("ipqualityscore")
        if score is None or str(r.get("id")) in tried or int(score) > int(product["max_score"]):
            continue
        price = await provider.price(int(product["duration_hours"]), int(score))
        return r, price
    return None


async def _credit(db: Database, user_id: int, amount: int) -> int:
    async with db.transaction() as tx:
        await tx.execute("UPDATE users SET balance = balance + ? WHERE id = ?", (amount, user_id))
        return int(await tx.fetchval("SELECT balance FROM users WHERE id = ?", (user_id,), default=0))


async def _safe_provider_refund(provider: ProviderClient, order_id: int, comment: str) -> bool:
    try:
        await provider.auto_refund(order_id, comment)
        return True
    except ProviderError as exc:
        logger.error("Provider auto_refund failed for order %s: %s", order_id, exc.msg)
        return False


async def purchase_api_proxy(
    db: Database,
    provider: ProviderClient,
    checker: ProxyChecker,
    user_id: int,
    product_id: int,
    accepted_price: int,
    max_checks: int,
) -> ApiPurchaseResult:
    product = await db.fetchone(
        "SELECT * FROM products WHERE id = ? AND is_active = 1 AND source = 'api'", (product_id,)
    )
    user = await db.fetchone("SELECT id, tg_id, balance, is_banned FROM users WHERE id = ?", (user_id,))
    if product is None or user is None or user["is_banned"] or not provider.enabled:
        raise PurchaseError("product_unavailable")
    if accepted_price <= 0:
        raise PurchaseError("product_unavailable")
    hours = int(product["duration_hours"])
    pname = h(product["name"])
    tg = user["tg_id"]
    markup = await queries.get_markup(db)
    tried: set[str] = set()

    # ---- 1. find the first proxy and fix the final price (nothing is charged yet) ----
    try:
        found = await _find(provider, product, tried)
    except ProviderError as exc:
        raise PurchaseError(
            "api_failed",
            admin_msg=(
                f"⚠️ <b>Provider error</b> while searching for product #{product_id} ({pname}): "
                f"<code>{h(exc.msg)}</code>. User <code>{tg}</code> was not charged."
            ),
        ) from exc
    if found is None:
        raise PurchaseError(
            "api_no_proxy",
            admin_msg=(
                f"⚠️ No proxy found at the provider for product #{product_id} ({pname}) "
                f"(score ≤ {product['max_score']}). User <code>{tg}</code> was not charged."
            ),
        )
    cand, base_price = found
    final = apply_markup(base_price, markup)
    if final > accepted_price:
        raise PriceChanged(final)
    sale = accepted_price  # list price; always >= final >= provider price

    # ---- 2. charge the customer ----
    async with db.transaction() as tx:
        res = await tx.execute(
            "UPDATE users SET balance = balance - ? WHERE id = ? AND balance >= ?", (sale, user_id, sale)
        )
        if res.rowcount != 1:
            raise PurchaseError("insufficient")

    # ---- 3. buy, check, swap dead ones ----
    dead = 0
    last_note = ""
    for attempt in range(1, max(1, max_checks) + 1):
        if attempt > 1:
            try:
                found = await _find(provider, product, tried)
            except ProviderError as exc:
                last_note = f"search failed: {exc.msg}"
                break
            if found is None:
                last_note = "no more matching proxies"
                break
            cand, base_price = found
            if apply_markup(base_price, markup) > sale:
                last_note = "next proxy costs more than the customer paid"
                break
        tried.add(str(cand["id"]))

        try:
            order = await provider.buy(str(cand["id"]), hours)
        except ProviderError as exc:
            logger.error("Provider buy failed (product %s): %s", product_id, exc.msg)
            if exc.low_balance:
                balance = await _credit(db, user_id, sale)
                raise PurchaseError(
                    "api_failed",
                    admin_msg=(
                        f"🚨 <b>Provider balance is too low — please recharge the provider balance!</b>\n"
                        f"Product #{product_id} ({pname}), user <code>{tg}</code> was refunded.\n"
                        f"Provider said: <code>{h(exc.msg)}</code>"
                    ),
                ) from exc
            if exc.uncertain:
                await _credit(db, user_id, sale)
                raise PurchaseError(
                    "api_failed",
                    admin_msg=(
                        f"⚠️ Buy request to the provider got no clear answer (product #{product_id}, {pname}). "
                        f"User <code>{tg}</code> was refunded. Please check the provider's order list "
                        f"for proxy id <code>{h(cand['id'])}</code>."
                    ),
                ) from exc
            last_note = f"buy failed: {exc.msg}"
            continue  # e.g. the proxy was just rented by someone else -> try the next one

        try:
            provider_order_id = int(order["id"])
            proxy = {
                "host": str(order["socks_external_ip"]),
                "port": int(order["socks_external_port"]),
                "username": str(order["socks_username"]),
                "password": str(order["socks_password"]),
            }
            cost = price_minor_up(Decimal(str(order.get("price", base_price))))
        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
            await _credit(db, user_id, sale)
            raise PurchaseError(
                "api_failed",
                admin_msg=(
                    f"⚠️ Provider returned an unreadable order for product #{product_id} ({pname}). "
                    f"User <code>{tg}</code> was refunded. Check the provider's order list for proxy "
                    f"id <code>{h(cand['id'])}</code>."
                ),
            ) from exc

        if not await checker.check(proxy):
            dead += 1
            logger.warning("API order %s: proxy failed the check, refunding at provider", provider_order_id)
            ok = await _safe_provider_refund(provider, provider_order_id, "Proxy failed connectivity check")
            if not ok:
                last_note = f"provider auto_refund failed for order {provider_order_id}"
            continue

        # ---- 4. save the order ----
        now = utcnow()
        sold_at = to_db(now)
        expires_at = to_db(now + timedelta(hours=hours))
        try:
            async with db.transaction() as tx:
                await tx.execute(
                    "INSERT INTO proxies (product_id, host, port, username, password, status, sold_to, "
                    "sold_at, expires_at, reminded) VALUES (?, ?, ?, ?, ?, 'sold', ?, ?, ?, ?) "
                    "ON CONFLICT(host, port, username, password) DO UPDATE SET product_id = excluded.product_id, "
                    "status = 'sold', sold_to = excluded.sold_to, sold_at = excluded.sold_at, "
                    "expires_at = excluded.expires_at, reminded = excluded.reminded",
                    (
                        product_id, proxy["host"], proxy["port"], proxy["username"], proxy["password"],
                        user_id, sold_at, expires_at, 1 if hours <= 24 else 0,  # no "<24h left" reminder
                    ),
                )
                proxy_id = await tx.fetchval(
                    "SELECT id FROM proxies WHERE host = ? AND port = ? AND username = ? AND password = ?",
                    (proxy["host"], proxy["port"], proxy["username"], proxy["password"]),
                )
                o = await tx.execute(
                    "INSERT INTO orders (user_id, product_id, proxy_id, price, created_at, provider_order_id, cost) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (user_id, product_id, proxy_id, sale, sold_at, provider_order_id, cost),
                )
                order_id = int(o.lastrowid or 0)
        except Exception as exc:
            logger.exception("Could not save API order %s", provider_order_id)
            await _credit(db, user_id, sale)
            await _safe_provider_refund(provider, provider_order_id, "Bot could not save the order")
            raise PurchaseError(
                "api_failed",
                admin_msg=(
                    f"🚨 Could not save provider order <code>{provider_order_id}</code> in the database "
                    f"(<code>{h(repr(exc))}</code>). User <code>{tg}</code> was refunded and a provider "
                    f"refund was requested. Please verify."
                ),
            ) from exc

        balance = int(await db.fetchval("SELECT balance FROM users WHERE id = ?", (user_id,), default=0))
        logger.info(
            "API order #%s: user=%s product=%s provider_order=%s price=%s cost=%s",
            order_id, user_id, product_id, provider_order_id, sale, cost,
        )
        return ApiPurchaseResult(order_id, product, proxy, expires_at, balance, sale, cost, provider_order_id)

    # ---- all attempts failed: refund the customer ----
    await _credit(db, user_id, sale)
    logger.error("API purchase refunded: product %s user %s (%s)", product_id, user_id, last_note)
    raise PurchaseError(
        "refunded",
        dead_count=dead,
        admin_msg=(
            f"⚠️ <b>Refund issued</b>: no working proxy for API product #{product_id} ({pname}). "
            f"{dead} proxies failed the check. User <code>{tg}</code> was refunded."
            + (f"\nLast problem: <code>{h(last_note)}</code>" if last_note else "")
        ),
    )
