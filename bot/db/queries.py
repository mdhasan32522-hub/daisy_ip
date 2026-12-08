"""All SQL lives here. Money values are integers (minor units)."""
from __future__ import annotations

import sqlite3
from decimal import Decimal, InvalidOperation

from bot.db.database import Database
from bot.utils import now_db


class DuplicateTrxError(Exception):
    pass


# ======================= users =======================
async def get_user_by_tg(db: Database, tg_id: int) -> dict | None:
    return await db.fetchone("SELECT * FROM users WHERE tg_id = ?", (tg_id,))


async def ensure_user(db: Database, tg_id: int, username: str | None, default_lang: str) -> dict:
    user = await get_user_by_tg(db, tg_id)
    if user is None:
        async with db.transaction() as tx:
            await tx.execute(
                "INSERT OR IGNORE INTO users (tg_id, username, lang, created_at) VALUES (?, ?, ?, ?)",
                (tg_id, username, default_lang, now_db()),
            )
        user = await get_user_by_tg(db, tg_id)
    elif user["username"] != username:
        async with db.transaction() as tx:
            await tx.execute("UPDATE users SET username = ? WHERE tg_id = ?", (username, tg_id))
        user["username"] = username
    assert user is not None
    return user


async def set_lang(db: Database, tg_id: int, lang: str) -> None:
    async with db.transaction() as tx:
        await tx.execute("UPDATE users SET lang = ? WHERE tg_id = ?", (lang, tg_id))


async def find_user(db: Database, query: str) -> dict | None:
    q = query.strip()
    if q.lstrip("-").isdigit():
        return await get_user_by_tg(db, int(q))
    return await db.fetchone(
        "SELECT * FROM users WHERE lower(username) = lower(?)", (q.lstrip("@"),)
    )


async def set_ban(db: Database, tg_id: int, banned: bool) -> None:
    async with db.transaction() as tx:
        await tx.execute("UPDATE users SET is_banned = ? WHERE tg_id = ?", (int(banned), tg_id))


async def adjust_balance(db: Database, tg_id: int, delta: int) -> int | None:
    """Add (delta>0) or remove (delta<0). Returns new balance, or None if it would go negative."""
    async with db.transaction() as tx:
        res = await tx.execute(
            "UPDATE users SET balance = balance + ? WHERE tg_id = ? AND balance + ? >= 0",
            (delta, tg_id, delta),
        )
        if res.rowcount != 1:
            return None
        return await tx.fetchval("SELECT balance FROM users WHERE tg_id = ?", (tg_id,))


async def broadcast_targets(db: Database) -> list[int]:
    rows = await db.fetchall("SELECT tg_id FROM users WHERE is_banned = 0 ORDER BY id")
    return [r["tg_id"] for r in rows]


# ======================= products =======================
_STOCK = "(SELECT COUNT(*) FROM proxies x WHERE x.product_id = p.id AND x.status = 'available')"


async def active_countries(db: Database) -> list[str]:
    rows = await db.fetchall(
        "SELECT DISTINCT country FROM products WHERE is_active = 1 ORDER BY country"
    )
    return [r["country"] for r in rows]


async def products_by_country(db: Database, country: str) -> list[dict]:
    return await db.fetchall(
        f"SELECT p.*, {_STOCK} AS stock FROM products p "
        "WHERE p.is_active = 1 AND p.country = ? ORDER BY p.price",
        (country,),
    )


async def get_product(db: Database, product_id: int) -> dict | None:
    return await db.fetchone(
        f"SELECT p.*, {_STOCK} AS stock FROM products p WHERE p.id = ?", (product_id,)
    )


async def active_products(db: Database) -> list[dict]:
    return await db.fetchall(
        f"SELECT p.*, {_STOCK} AS stock FROM products p WHERE p.is_active = 1 ORDER BY p.country, p.price"
    )


async def list_products(db: Database) -> list[dict]:
    return await db.fetchall(
        f"SELECT p.*, {_STOCK} AS stock FROM products p ORDER BY p.is_active DESC, p.country, p.price"
    )


async def create_product(
    db: Database, name: str, country: str, ptype: str, duration_days: int, price: int
) -> int:
    async with db.transaction() as tx:
        res = await tx.execute(
            "INSERT INTO products (name, country, type, duration_days, price, is_active) "
            "VALUES (?, ?, ?, ?, ?, 1)",
            (name, country, ptype, duration_days, price),
        )
        return int(res.lastrowid or 0)


async def create_api_product(
    db: Database,
    name: str,
    country: str,
    region: str,
    city: str,
    isp: str,
    hours: int,
    max_score: int,
) -> int:
    """API product: price is computed from the provider price x markup, so `price` is only a placeholder."""
    async with db.transaction() as tx:
        res = await tx.execute(
            "INSERT INTO products (name, country, type, duration_days, price, is_active, source, "
            "duration_hours, max_score, region, city, isp) "
            "VALUES (?, ?, 'residential', ?, 1, 1, 'api', ?, ?, ?, ?, ?)",
            (name, country, max(1, -(-hours // 24)), hours, max_score, region or None, city or None, isp or None),
        )
        return int(res.lastrowid or 0)


_EDITABLE = {"name", "country", "price", "duration_days", "duration_hours", "max_score", "region"}


async def update_product(db: Database, product_id: int, field: str, value: object) -> None:
    if field not in _EDITABLE:
        raise ValueError(f"field {field!r} is not editable")
    async with db.transaction() as tx:
        await tx.execute(f"UPDATE products SET {field} = ? WHERE id = ?", (value, product_id))


async def toggle_product(db: Database, product_id: int) -> None:
    async with db.transaction() as tx:
        await tx.execute(
            "UPDATE products SET is_active = 1 - is_active WHERE id = ?", (product_id,)
        )


async def set_product_active(db: Database, product_id: int, active: bool) -> None:
    async with db.transaction() as tx:
        await tx.execute(
            "UPDATE products SET is_active = ? WHERE id = ?", (int(active), product_id)
        )


async def available_proxies(
    db: Database, product_id: int, limit: int = 8, offset: int = 0
) -> tuple[list[dict], int]:
    rows = await db.fetchall(
        "SELECT id, host, port FROM proxies WHERE product_id = ? AND status = 'available' "
        "ORDER BY id LIMIT ? OFFSET ?",
        (product_id, limit, offset),
    )
    total = await db.fetchval(
        "SELECT COUNT(*) FROM proxies WHERE product_id = ? AND status = 'available'",
        (product_id,),
        default=0,
    )
    return rows, int(total)


async def get_available_proxy(db: Database, product_id: int, proxy_id: int) -> dict | None:
    return await db.fetchone(
        "SELECT id, host, port FROM proxies WHERE id = ? AND product_id = ? AND status = 'available'",
        (proxy_id, product_id),
    )


# ======================= settings =======================
DEFAULT_MARKUP = Decimal("225")


async def get_setting(db: Database, key: str, default: str | None = None) -> str | None:
    return await db.fetchval("SELECT value FROM settings WHERE key = ?", (key,), default=default)


async def set_setting(db: Database, key: str, value: str) -> None:
    async with db.transaction() as tx:
        await tx.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


async def get_markup(db: Database) -> Decimal:
    raw = await get_setting(db, "markup_percent")
    try:
        value = Decimal(raw) if raw is not None else DEFAULT_MARKUP
    except InvalidOperation:
        return DEFAULT_MARKUP
    return value if value.is_finite() and value >= 0 else DEFAULT_MARKUP


async def set_markup(db: Database, value: Decimal) -> None:
    await set_setting(db, "markup_percent", format(value.normalize(), "f"))


async def get_base_cost_override(db: Database) -> Decimal | None:
    raw = await get_setting(db, "base_cost_override")
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    return value if value.is_finite() and value > 0 else None


async def set_base_cost_override(db: Database, value: Decimal | None) -> None:
    await set_setting(db, "base_cost_override", "" if value is None else format(value.normalize(), "f"))


async def is_ai_enabled(db: Database) -> bool:
    raw = await get_setting(db, "ai_enabled", "1")
    return raw != "0"


async def set_ai_enabled(db: Database, enabled: bool) -> None:
    await set_setting(db, "ai_enabled", "1" if enabled else "0")


async def is_maintenance(db: Database) -> bool:
    raw = await get_setting(db, "maintenance_mode", "0")
    return raw == "1"


async def set_maintenance(db: Database, enabled: bool) -> None:
    await set_setting(db, "maintenance_mode", "1" if enabled else "0")


_GUARD_MODES = frozenset({"balanced", "low", "strict"})


async def get_proxy_guard_mode(db: Database, default: str = "balanced") -> str:
    raw = (await get_setting(db, "proxy_guard_mode") or "").strip().lower()
    if raw in _GUARD_MODES:
        return raw
    return default if default in _GUARD_MODES else "balanced"


async def set_proxy_guard_mode(db: Database, mode: str) -> None:
    val = mode.strip().lower()
    if val not in _GUARD_MODES:
        raise ValueError(f"Invalid proxy guard mode: {mode!r}")
    await set_setting(db, "proxy_guard_mode", val)


async def delete_product(db: Database, product_id: int) -> tuple[bool, int]:
    """Delete a product if it has no orders. Returns (deleted, order_count)."""
    async with db.transaction() as tx:
        orders = int(await tx.fetchval("SELECT COUNT(*) FROM orders WHERE product_id = ?", (product_id,), default=0))
        if orders > 0:
            await tx.execute("UPDATE products SET is_active = 0 WHERE id = ?", (product_id,))
            return False, orders
        await tx.execute("DELETE FROM proxies WHERE product_id = ?", (product_id,))
        await tx.execute("DELETE FROM products WHERE id = ?", (product_id,))
        return True, 0


async def dead_proxies_count(db: Database) -> int:
    return int(
        await db.fetchval(
            "SELECT COUNT(*) FROM proxies p WHERE p.status = 'dead' "
            "AND NOT EXISTS (SELECT 1 FROM orders o WHERE o.proxy_id = p.id)",
            default=0,
        )
    )


async def clean_dead_proxies(db: Database) -> int:
    async with db.transaction() as tx:
        res = await tx.execute(
            "DELETE FROM proxies WHERE status = 'dead' "
            "AND NOT EXISTS (SELECT 1 FROM orders o WHERE o.proxy_id = proxies.id)"
        )
        return res.rowcount


async def recent_orders(db: Database, limit: int = 15) -> list[dict]:
    return await db.fetchall(
        "SELECT o.id, o.price, o.cost, o.created_at, u.tg_id, u.username, p.name, p.country, p.source "
        "FROM orders o JOIN users u ON u.id = o.user_id JOIN products p ON p.id = o.product_id "
        "ORDER BY o.id DESC LIMIT ?",
        (limit,),
    )


# ======================= stock =======================
async def add_proxies(
    db: Database, product_id: int, entries: list[tuple[str, int, str, str]]
) -> int:
    """Insert proxies, silently skipping duplicates. Returns number added."""
    added = 0
    async with db.transaction() as tx:
        for host, port, user, pwd in entries:
            res = await tx.execute(
                "INSERT OR IGNORE INTO proxies (product_id, host, port, username, password, status) "
                "VALUES (?, ?, ?, ?, ?, 'available')",
                (product_id, host, port, user, pwd),
            )
            added += res.rowcount
    return added


async def stock_report(db: Database) -> list[dict]:
    return await db.fetchall(
        "SELECT p.id, p.name, p.country, p.is_active, "
        "SUM(CASE WHEN x.status = 'available' THEN 1 ELSE 0 END) AS available, "
        "SUM(CASE WHEN x.status = 'sold' THEN 1 ELSE 0 END) AS sold, "
        "SUM(CASE WHEN x.status = 'dead' THEN 1 ELSE 0 END) AS dead "
        "FROM products p LEFT JOIN proxies x ON x.product_id = p.id "
        "GROUP BY p.id ORDER BY p.is_active DESC, p.country, p.name"
    )


# ======================= deposits =======================
async def create_deposit(db: Database, user_id: int, method: str, amount: int, trx_id: str) -> int:
    try:
        async with db.transaction() as tx:
            exists = await tx.fetchval("SELECT 1 FROM deposits WHERE trx_id = ?", (trx_id,))
            if exists:
                raise DuplicateTrxError(trx_id)
            res = await tx.execute(
                "INSERT INTO deposits (user_id, method, amount, trx_id, status, created_at) "
                "VALUES (?, ?, ?, ?, 'pending', ?)",
                (user_id, method, amount, trx_id, now_db()),
            )
            return int(res.lastrowid or 0)
    except sqlite3.IntegrityError as exc:  # UNIQUE(trx_id) safety net
        raise DuplicateTrxError(trx_id) from exc


async def trx_exists(db: Database, trx_id: str) -> bool:
    return bool(await db.fetchval("SELECT 1 FROM deposits WHERE trx_id = ?", (trx_id,)))


_DEP_SELECT = (
    "SELECT d.*, u.tg_id, u.username, u.lang FROM deposits d JOIN users u ON u.id = d.user_id "
)


async def get_deposit(db: Database, deposit_id: int) -> dict | None:
    return await db.fetchone(_DEP_SELECT + "WHERE d.id = ?", (deposit_id,))


async def pending_deposits(db: Database, limit: int = 10) -> tuple[list[dict], int]:
    rows = await db.fetchall(
        _DEP_SELECT + "WHERE d.status = 'pending' ORDER BY d.id LIMIT ?", (limit,)
    )
    total = await db.fetchval("SELECT COUNT(*) FROM deposits WHERE status = 'pending'", default=0)
    return rows, int(total)


async def approve_deposit(db: Database, deposit_id: int) -> dict | None:
    """Atomically approve + credit. Returns deposit dict with new balance, or None if not pending."""
    async with db.transaction() as tx:
        res = await tx.execute(
            "UPDATE deposits SET status = 'approved', processed_at = ? "
            "WHERE id = ? AND status = 'pending'",
            (now_db(), deposit_id),
        )
        if res.rowcount != 1:
            return None
        dep = await tx.fetchone(_DEP_SELECT + "WHERE d.id = ?", (deposit_id,))
        assert dep is not None
        await tx.execute(
            "UPDATE users SET balance = balance + ? WHERE id = ?", (dep["amount"], dep["user_id"])
        )
        dep["new_balance"] = await tx.fetchval(
            "SELECT balance FROM users WHERE id = ?", (dep["user_id"],)
        )
        return dep


async def reject_deposit(db: Database, deposit_id: int, reason: str | None) -> dict | None:
    async with db.transaction() as tx:
        res = await tx.execute(
            "UPDATE deposits SET status = 'rejected', reject_reason = ?, processed_at = ? "
            "WHERE id = ? AND status = 'pending'",
            (reason, now_db(), deposit_id),
        )
        if res.rowcount != 1:
            return None
        return await tx.fetchone(_DEP_SELECT + "WHERE d.id = ?", (deposit_id,))


# ======================= orders =======================
async def active_orders(db: Database, user_id: int, now: str, limit: int = 30) -> list[dict]:
    return await db.fetchall(
        "SELECT o.id AS order_id, o.price, o.created_at, p.name, p.country, "
        "x.host, x.port, x.username, x.password, x.expires_at "
        "FROM orders o JOIN proxies x ON x.id = o.proxy_id JOIN products p ON p.id = o.product_id "
        "WHERE o.user_id = ? AND x.status = 'sold' AND x.expires_at > ? "
        "ORDER BY x.expires_at LIMIT ?",
        (user_id, now, limit),
    )


async def sales_since(db: Database, since: str) -> tuple[int, int]:
    row = await db.fetchone(
        "SELECT COUNT(*) AS n, COALESCE(SUM(price), 0) AS revenue FROM orders WHERE created_at >= ?",
        (since,),
    )
    assert row is not None
    return int(row["n"]), int(row["revenue"])


async def general_stats(db: Database) -> dict:
    row = await db.fetchone(
        "SELECT (SELECT COUNT(*) FROM users) AS users, "
        "(SELECT COUNT(*) FROM users WHERE is_banned = 1) AS banned, "
        "(SELECT COALESCE(SUM(balance), 0) FROM users) AS balances, "
        "(SELECT COUNT(*) FROM deposits WHERE status = 'pending') AS pending, "
        "(SELECT COUNT(*) FROM orders) AS orders_all, "
        "(SELECT COALESCE(SUM(price), 0) FROM orders) AS revenue_all, "
        "(SELECT COALESCE(SUM(price - cost), 0) FROM orders WHERE cost IS NOT NULL) AS profit_all, "
        "(SELECT COUNT(*) FROM orders WHERE cost IS NOT NULL) AS api_orders"
    )
    assert row is not None
    return row


# ======================= reminders =======================
async def due_reminders(db: Database, now: str, until: str) -> list[dict]:
    return await db.fetchall(
        "SELECT x.id AS proxy_id, x.host, x.port, x.username, x.password, x.expires_at, "
        "o.id AS order_id, p.name, u.tg_id, u.lang "
        "FROM proxies x JOIN orders o ON o.proxy_id = x.id "
        "JOIN products p ON p.id = o.product_id JOIN users u ON u.id = o.user_id "
        "WHERE x.status = 'sold' AND x.reminded = 0 AND x.expires_at > ? AND x.expires_at <= ? "
        "AND u.is_banned = 0",
        (now, until),
    )


async def mark_reminded(db: Database, proxy_id: int) -> None:
    async with db.transaction() as tx:
        await tx.execute("UPDATE proxies SET reminded = 1 WHERE id = ?", (proxy_id,))
