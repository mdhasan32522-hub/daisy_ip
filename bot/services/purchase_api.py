"""Purchase flow for API products (upstream Short-Term Residential 24h proxies).

live base cost x markup -> live location availability check -> charge customer ->
provider generate -> proxy check -> deliver.
If the exact requested location is unavailable at the provider, raises
PurchaseError("api_no_proxy", suggest_alternatives=True) so the handler triggers
AI Smart Alternative Suggestions. We never sell below the provider base cost.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from bot.db import queries
from bot.db.database import Database
from bot.services.provider import ProviderClient, ProviderError, normalize_country_code, normalize_state_code
from bot.services.proxy_checker import ProxyChecker, ProxyGuardReport
from bot.services.purchase import PurchaseError
from bot.utils import apply_markup, bind_customer_credentials, h, price_minor_up, to_db, utcnow

logger = logging.getLogger(__name__)


class PriceChanged(Exception):
    """The live price is higher than the price the customer accepted. Nothing was charged."""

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
    provider_order_id: int | None
    guard: ProxyGuardReport = ProxyGuardReport(ok=True, dns_action="SKIPPED")


async def resolve_base_cost(db: Database, provider: ProviderClient, hours: int = 24, *, force: bool = False):
    """Return admin base cost override if set in SQLite, else auto-fetch live from provider."""
    override = await queries.get_base_cost_override(db)
    if override is not None:
        return override
    return await provider.price(hours, force=force)


async def list_price(db: Database, provider: ProviderClient, product: dict) -> int | None:
    """Price shown in the shop: provider base cost x markup. None if provider is disabled."""
    if not provider.enabled:
        return None
    hours = int(product.get("duration_hours") or 24)
    try:
        base = await resolve_base_cost(db, provider, hours)
    except ProviderError as exc:
        logger.warning("Price lookup failed for product %s: %s", product["id"], exc.msg)
        return None
    return apply_markup(base, await queries.get_markup(db))


async def _credit(db: Database, user_id: int, amount: int) -> int:
    async with db.transaction() as tx:
        await tx.execute("UPDATE users SET balance = balance + ? WHERE id = ?", (amount, user_id))
        return int(await tx.fetchval("SELECT balance FROM users WHERE id = ?", (user_id,), default=0))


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

    hours = int(product.get("duration_hours") or 24)
    pname = h(product["name"])
    tg = user["tg_id"]
    country = str(product["country"])
    state = str(product.get("region") or "")
    cc = normalize_country_code(country)
    sc = normalize_state_code(state)
    loc_label = f"{cc}/{sc}" if sc else cc

    # ---- 1. verify live base cost & markup before charging ----
    markup = await queries.get_markup(db)
    try:
        base_price = await resolve_base_cost(db, provider, hours)
    except ProviderError as exc:
        raise PurchaseError(
            "api_failed",
            admin_msg=(
                f"⚠️ <b>Provider pricing error</b> for product #{product_id} ({pname}): "
                f"<code>{h(exc.msg)}</code>. User <code>{tg}</code> was not charged."
            ),
        ) from exc

    final = apply_markup(base_price, markup)
    if final > accepted_price:
        raise PriceChanged(final)
    sale = accepted_price  # list price; always >= final >= provider base cost
    cost = price_minor_up(base_price)

    # ---- 2. live provider inventory pre-check (nothing charged yet) ----
    available, _ = await provider.check_location_available(country, state)
    if available is False:
        raise PurchaseError(
            "api_no_proxy",
            suggest_alternatives=True,
            admin_msg=(
                f"⚠️ Provider live inventory does not have <code>{h(loc_label)}</code> right now "
                f"(product #{product_id}, {pname}). User <code>{tg}</code> was not charged; showing alternatives."
            ),
        )

    # ---- 3. atomically charge the customer ----
    async with db.transaction() as tx:
        res = await tx.execute(
            "UPDATE users SET balance = balance - ? WHERE id = ? AND balance >= ?", (sale, user_id, sale)
        )
        if res.rowcount != 1:
            raise PurchaseError("insufficient")

    # ---- 4. generate from provider, bind & verify with Proxy Guard before delivery ----
    strict_dns = await queries.is_strict_dns_guard(db, default=checker.strict_dns)
    dead = 0
    last_note = ""
    attempts = max(1, min(int(max_checks), 3))  # short-term generation consumes quota -> cap retries safely
    for _ in range(attempts):
        try:
            gen = await provider.generate_short(country, state, count=1)
        except ProviderError as exc:
            logger.error("Provider generation failed (product %s): %s", product_id, exc.msg)
            if exc.low_balance:
                await _credit(db, user_id, sale)
                raise PurchaseError(
                    "api_failed",
                    admin_msg=(
                        f"🚨 <b>Provider quota / balance is too low — please recharge!</b>\n"
                        f"Product #{product_id} ({pname}), user <code>{tg}</code> was refunded.\n"
                        f"Provider said: <code>{h(exc.msg)}</code>"
                    ),
                ) from exc
            if exc.uncertain:
                await _credit(db, user_id, sale)
                raise PurchaseError(
                    "api_failed",
                    admin_msg=(
                        f"⚠️ Provider request got no clear answer for product #{product_id} ({pname}, "
                        f"<code>{h(loc_label)}</code>). User <code>{tg}</code> was refunded. "
                        "Please check your provider order list."
                    ),
                ) from exc
            # Likely location unavailable / validation rejection -> refund & suggest alternatives
            await _credit(db, user_id, sale)
            raise PurchaseError(
                "api_no_proxy",
                suggest_alternatives=True,
                admin_msg=(
                    f"⚠️ Provider could not generate <code>{h(loc_label)}</code> for product #{product_id} ({pname}): "
                    f"<code>{h(exc.msg)}</code>. User <code>{tg}</code> was refunded; showing alternatives."
                ),
            ) from exc

        proxies = gen.get("proxies") or []
        if not proxies:
            await _credit(db, user_id, sale)
            raise PurchaseError(
                "api_no_proxy",
                suggest_alternatives=True,
                admin_msg=(
                    f"⚠️ Provider returned 0 proxies for <code>{h(loc_label)}</code> (product #{product_id}, {pname}; "
                    f"failedCount={gen.get('failed_count', 0)}). User <code>{tg}</code> was refunded; showing alternatives."
                ),
            )

        raw_proxy = proxies[0]
        guard = await checker.verify_and_bind(raw_proxy, strict_dns=strict_dns, expected_country=cc)
        if not guard.ok:
            dead += 1
            last_note = ", ".join(guard.block_reasons) or "failed Proxy Guard check"
            logger.warning(
                "Provider proxy for product #%s blocked by Proxy Guard (attempt %s): %s",
                product_id, dead, last_note,
            )
            continue

        # Bind verified upstream proxy into final customer credentials
        proxy = bind_customer_credentials(raw_proxy, custom_host=provider.custom_host)

        # ---- 5. save bound credentials + order ----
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
                        user_id, sold_at, expires_at, 1 if hours <= 24 else 0,
                    ),
                )
                proxy_id = await tx.fetchval(
                    "SELECT id FROM proxies WHERE host = ? AND port = ? AND username = ? AND password = ?",
                    (proxy["host"], proxy["port"], proxy["username"], proxy["password"]),
                )
                o = await tx.execute(
                    "INSERT INTO orders (user_id, product_id, proxy_id, price, created_at, provider_order_id, cost) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (user_id, product_id, proxy_id, sale, sold_at, None, cost),
                )
                order_id = int(o.lastrowid or 0)
        except Exception as exc:
            logger.exception("Could not save API order for product #%s", product_id)
            await _credit(db, user_id, sale)
            raise PurchaseError(
                "api_failed",
                admin_msg=(
                    f"🚨 Could not save provider order in the database for product #{product_id} ({pname}): "
                    f"<code>{h(repr(exc))}</code>. User <code>{tg}</code> was refunded."
                ),
            ) from exc

        balance = int(await db.fetchval("SELECT balance FROM users WHERE id = ?", (user_id,), default=0))
        logger.info(
            "API order #%s: user=%s product=%s loc=%s price=%s cost=%s guard=%s",
            order_id, user_id, product_id, loc_label, sale, cost, guard.dns_action,
        )
        return ApiPurchaseResult(order_id, product, proxy, expires_at, balance, sale, cost, None, guard)

    # ---- all Proxy Guard checks failed: refund the customer ----
    await _credit(db, user_id, sale)
    logger.error("API purchase refunded: product %s user %s (%s)", product_id, user_id, last_note)
    raise PurchaseError(
        "refunded",
        dead_count=dead,
        admin_msg=(
            f"⚠️ <b>Refund issued</b>: generated provider proxies for product #{product_id} ({pname}, "
            f"<code>{h(loc_label)}</code>) blocked by Proxy Guard ({dead} tried: <code>{h(last_note)}</code>). "
            f"User <code>{tg}</code> was refunded."
        ),
    )
