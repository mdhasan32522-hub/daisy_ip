"""Atomic purchase flow.

1. One write transaction: check balance, take one *available* proxy
   (UPDATE ... WHERE status='available'), mark it sold, deduct balance,
   create order. Any failure rolls everything back.
2. Test the proxy outside the transaction (network call).
3. If dead: in a new transaction mark it dead and swap in the next
   available proxy on the same order. If none left (or MAX_PROXY_CHECKS
   reached), refund the balance and delete the order.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from bot.db import queries
from bot.db.database import Database, Tx
from bot.services.proxy_checker import ProxyChecker, ProxyGuardReport
from bot.utils import to_db, utcnow

logger = logging.getLogger(__name__)


class PurchaseError(Exception):
    """code is an i18n key: insufficient | out_of_stock | product_unavailable | refunded | api_no_proxy | api_failed"""

    def __init__(
        self,
        code: str,
        dead_count: int = 0,
        admin_msg: str | None = None,
        *,
        suggest_alternatives: bool = False,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.dead_count = dead_count
        self.admin_msg = admin_msg  # if set, the handler sends this (HTML) to the admins
        self.suggest_alternatives = suggest_alternatives


@dataclass
class PurchaseResult:
    order_id: int
    product: dict
    proxy: dict
    expires_at: str
    balance: int
    price: int
    guard: ProxyGuardReport = ProxyGuardReport(ok=True, dns_action="SKIPPED")


async def _take_proxy(
    tx: Tx,
    product_id: int,
    user_id: int,
    sold_at: str,
    expires_at: str,
    preferred_proxy_id: int | None = None,
) -> dict | None:
    proxy = None
    if preferred_proxy_id:
        proxy = await tx.fetchone(
            "SELECT * FROM proxies WHERE id = ? AND product_id = ? AND status = 'available'",
            (preferred_proxy_id, product_id),
        )
    if proxy is None:
        proxy = await tx.fetchone(
            "SELECT * FROM proxies WHERE product_id = ? AND status = 'available' ORDER BY id LIMIT 1",
            (product_id,),
        )
    if proxy is None:
        return None
    res = await tx.execute(
        "UPDATE proxies SET status = 'sold', sold_to = ?, sold_at = ?, expires_at = ?, reminded = 0 "
        "WHERE id = ? AND status = 'available'",
        (user_id, sold_at, expires_at, proxy["id"]),
    )
    if res.rowcount != 1:  # cannot happen while the write lock is held, but never oversell
        return None
    return proxy


async def purchase_proxy(
    db: Database,
    checker: ProxyChecker,
    user_id: int,
    product_id: int,
    max_checks: int,
    *,
    preferred_proxy_id: int | None = None,
) -> PurchaseResult:
    now = utcnow()
    sold_at = to_db(now)

    # ---- step 1: atomic reserve + charge ----
    async with db.transaction() as tx:
        user = await tx.fetchone("SELECT id, balance, is_banned FROM users WHERE id = ?", (user_id,))
        product = await tx.fetchone(
            "SELECT * FROM products WHERE id = ? AND is_active = 1", (product_id,)
        )
        if user is None or user["is_banned"] or product is None:
            raise PurchaseError("product_unavailable")
        price = int(product["price"])
        if user["balance"] < price:
            raise PurchaseError("insufficient")

        expires_at = to_db(now + timedelta(days=int(product["duration_days"])))
        proxy = await _take_proxy(
            tx, product_id, user_id, sold_at, expires_at, preferred_proxy_id=preferred_proxy_id
        )
        if proxy is None:
            raise PurchaseError("out_of_stock")

        res = await tx.execute(
            "UPDATE users SET balance = balance - ? WHERE id = ? AND balance >= ?",
            (price, user_id, price),
        )
        if res.rowcount != 1:
            raise PurchaseError("insufficient")  # rollback also frees the proxy

        order = await tx.execute(
            "INSERT INTO orders (user_id, product_id, proxy_id, price, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, product_id, proxy["id"], price, sold_at),
        )
        order_id = int(order.lastrowid or 0)

    # ---- step 2: verify with Proxy Guard, swap dead/leaking ones ----
    strict_dns = await queries.is_strict_dns_guard(db, default=checker.strict_dns)
    checks = 0
    dead = 0
    guard = ProxyGuardReport(ok=True, dns_action="SKIPPED")
    while True:
        checks += 1
        guard = await checker.verify_and_bind(proxy, strict_dns=strict_dns)
        if guard.ok:
            break
        dead += 1
        logger.warning(
            "Order #%s: proxy id=%s blocked by Proxy Guard (%s), marking dead",
            order_id, proxy["id"], ",".join(guard.block_reasons),
        )
        async with db.transaction() as tx:
            await tx.execute("UPDATE proxies SET status = 'dead' WHERE id = ?", (proxy["id"],))
            nxt = None
            if checks < max_checks:
                nxt = await _take_proxy(tx, product_id, user_id, sold_at, expires_at)
            if nxt is not None:
                await tx.execute("UPDATE orders SET proxy_id = ? WHERE id = ?", (nxt["id"], order_id))
            else:
                await tx.execute("DELETE FROM orders WHERE id = ?", (order_id,))
                await tx.execute(
                    "UPDATE users SET balance = balance + ? WHERE id = ?", (price, user_id)
                )
        if nxt is None:
            logger.error("Order #%s refunded: no working proxy for product %s", order_id, product_id)
            raise PurchaseError("refunded", dead_count=dead)
        proxy = nxt

    balance = int(await db.fetchval("SELECT balance FROM users WHERE id = ?", (user_id,), default=0))
    logger.info("Order #%s: user=%s product=%s proxy=%s price=%s", order_id, user_id, product_id, proxy["id"], price)
    return PurchaseResult(order_id, product, proxy, expires_at, balance, price, guard)
