"""SQLite connection, schema and transaction helper.

One shared aiosqlite connection is used. Every write goes through
`Database.transaction()`, which holds an asyncio.Lock and issues
BEGIN IMMEDIATE, so write transactions are fully serialized and a proxy
can never be sold twice.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Iterable

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tg_id       INTEGER NOT NULL UNIQUE,
    username    TEXT,
    balance     INTEGER NOT NULL DEFAULT 0 CHECK (balance >= 0),
    is_banned   INTEGER NOT NULL DEFAULT 0,
    lang        TEXT    NOT NULL DEFAULT 'en',
    created_at  TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    name           TEXT    NOT NULL,
    country        TEXT    NOT NULL,
    type           TEXT    NOT NULL CHECK (type IN ('residential', 'datacenter')),
    duration_days  INTEGER NOT NULL CHECK (duration_days > 0),
    price          INTEGER NOT NULL CHECK (price > 0),
    is_active      INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS proxies (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id  INTEGER NOT NULL REFERENCES products(id),
    host        TEXT    NOT NULL,
    port        INTEGER NOT NULL,
    username    TEXT    NOT NULL,
    password    TEXT    NOT NULL,
    status      TEXT    NOT NULL DEFAULT 'available'
                CHECK (status IN ('available', 'sold', 'dead')),
    sold_to     INTEGER REFERENCES users(id),
    sold_at     TEXT,
    expires_at  TEXT,
    reminded    INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_proxies_cred ON proxies(host, port, username, password);
CREATE INDEX IF NOT EXISTS ix_proxies_stock  ON proxies(product_id, status);
CREATE INDEX IF NOT EXISTS ix_proxies_expiry ON proxies(status, expires_at);

CREATE TABLE IF NOT EXISTS deposits (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL REFERENCES users(id),
    method         TEXT    NOT NULL CHECK (method IN ('bkash', 'nagad', 'usdt', 'usdt_bep20')),
    amount         INTEGER NOT NULL CHECK (amount > 0),
    trx_id         TEXT    NOT NULL UNIQUE,
    status         TEXT    NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending', 'approved', 'rejected')),
    reject_reason  TEXT,
    processed_at   TEXT,
    created_at     TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_deposits_status ON deposits(status);

CREATE TABLE IF NOT EXISTS orders (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    product_id  INTEGER NOT NULL REFERENCES products(id),
    proxy_id    INTEGER NOT NULL REFERENCES proxies(id),
    price       INTEGER NOT NULL,
    created_at  TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_orders_user    ON orders(user_id);
CREATE INDEX IF NOT EXISTS ix_orders_created ON orders(created_at);

CREATE TABLE IF NOT EXISTS settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);
"""

# Columns added after the first release. Applied with ALTER TABLE so old databases keep working.
MIGRATIONS: dict[str, list[tuple[str, str]]] = {
    "products": [
        ("source", "TEXT NOT NULL DEFAULT 'stock'"),  # 'stock' | 'api'
        ("duration_hours", "INTEGER"),
        ("max_score", "INTEGER"),
        ("region", "TEXT"),
        ("city", "TEXT"),
        ("isp", "TEXT"),
    ],
    "orders": [
        ("provider_order_id", "INTEGER"),
        ("cost", "INTEGER"),  # what we paid the provider (minor units); NULL for stock orders
    ],
}


@dataclass(frozen=True)
class ExecResult:
    rowcount: int
    lastrowid: int | None


async def _fetchone(conn: aiosqlite.Connection, sql: str, params: Iterable[Any]) -> dict | None:
    async with conn.execute(sql, tuple(params)) as cur:
        row = await cur.fetchone()
    return dict(row) if row is not None else None


async def _fetchall(conn: aiosqlite.Connection, sql: str, params: Iterable[Any]) -> list[dict]:
    async with conn.execute(sql, tuple(params)) as cur:
        rows = await cur.fetchall()
    return [dict(r) for r in rows]


class Tx:
    """Handle used inside a transaction (never takes the lock itself)."""

    def __init__(self, conn: aiosqlite.Connection) -> None:
        self.conn = conn

    async def execute(self, sql: str, params: Iterable[Any] = ()) -> ExecResult:
        cur = await self.conn.execute(sql, tuple(params))
        res = ExecResult(cur.rowcount, cur.lastrowid)
        await cur.close()
        return res

    async def fetchone(self, sql: str, params: Iterable[Any] = ()) -> dict | None:
        return await _fetchone(self.conn, sql, params)

    async def fetchall(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        return await _fetchall(self.conn, sql, params)

    async def fetchval(self, sql: str, params: Iterable[Any] = (), default: Any = None) -> Any:
        row = await self.fetchone(sql, params)
        return next(iter(row.values())) if row else default


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None -> autocommit; we issue BEGIN/COMMIT manually.
        self._conn = await aiosqlite.connect(self.path, isolation_level=None)
        self._conn.row_factory = aiosqlite.Row
        for pragma in (
            "PRAGMA journal_mode=WAL",
            "PRAGMA foreign_keys=ON",
            "PRAGMA busy_timeout=5000",
            "PRAGMA synchronous=NORMAL",
        ):
            await self._conn.execute(pragma)
        await self._conn.executescript(SCHEMA)
        await self._migrate()

    async def _migrate(self) -> None:
        for table, columns in MIGRATIONS.items():
            async with self.conn.execute(f"PRAGMA table_info({table})") as cur:
                existing = {row["name"] for row in await cur.fetchall()}
            for name, decl in columns:
                if name not in existing:
                    await self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected")
        return self._conn

    # ---- reads (no lock) ----
    async def fetchone(self, sql: str, params: Iterable[Any] = ()) -> dict | None:
        return await _fetchone(self.conn, sql, params)

    async def fetchall(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        return await _fetchall(self.conn, sql, params)

    async def fetchval(self, sql: str, params: Iterable[Any] = (), default: Any = None) -> Any:
        row = await self.fetchone(sql, params)
        return next(iter(row.values())) if row else default

    # ---- writes ----
    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Tx]:
        async with self._lock:
            await self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield Tx(self.conn)
            except BaseException:
                await self.conn.execute("ROLLBACK")
                raise
            else:
                await self.conn.execute("COMMIT")
