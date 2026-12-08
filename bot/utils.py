"""Small helpers: money, time, formatting, parsing."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation
from html import escape
from urllib.parse import quote
from zoneinfo import ZoneInfo

DT_FMT = "%Y-%m-%d %H:%M:%S"  # all timestamps stored in UTC with this format
MAX_AMOUNT_MINOR = 1_000_000_000  # 10,000,000.00 - sanity cap for any single amount

_BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")


# ---------- time ----------
def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def to_db(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(DT_FMT)


def now_db() -> str:
    return to_db(utcnow())


def from_db(value: str) -> datetime:
    return datetime.strptime(value, DT_FMT).replace(tzinfo=timezone.utc)


def fmt_dt(value: str | None, tz: str) -> str:
    if not value:
        return "-"
    return from_db(value).astimezone(ZoneInfo(tz)).strftime("%d %b %Y, %H:%M")


def local_midnight_utc(tz: str) -> str:
    local = datetime.now(ZoneInfo(tz)).replace(hour=0, minute=0, second=0, microsecond=0)
    return to_db(local)


# ---------- money (stored as integer minor units: poisha / cents) ----------
def fmt_money(minor: int, currency: str) -> str:
    sign = "-" if minor < 0 else ""
    minor = abs(int(minor))
    return f"{sign}{minor // 100:,}.{minor % 100:02d} {currency}"


def price_minor_up(price: Decimal) -> int:
    """Round a price UP to 2 decimals and return minor units (3.2412 -> 325)."""
    return int((price * 100).to_integral_value(rounding=ROUND_CEILING))


def apply_markup(provider_price: Decimal, markup_pct: Decimal) -> int:
    """Customer price in minor units = provider price x (1 + markup/100), rounded up."""
    return price_minor_up(provider_price * (1 + markup_pct / 100))


def parse_money(text: str | None) -> int | None:
    """'250.50' -> 25050. Returns None for invalid / non-positive / too large."""
    if not text:
        return None
    s = text.strip().translate(_BN_DIGITS).replace(",", "").replace(" ", "")
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    if not d.is_finite() or d <= 0:
        return None
    minor = int((d * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if minor <= 0 or minor > MAX_AMOUNT_MINOR:
        return None
    return minor


def parse_int(text: str | None) -> int | None:
    if not text:
        return None
    s = text.strip().translate(_BN_DIGITS)
    return int(s) if s.isdigit() else None


# ---------- html ----------
def h(value: object) -> str:
    return escape(str(value), quote=False)


# ---------- proxies ----------
def mask_ip(host: str) -> str:
    """Mask an IP/host for pre-purchase preview (e.g. 198.51.100.42 -> 198.51.100.xxx)."""
    s = str(host or "").strip()
    parts = s.split(".")
    if len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
        return f"{parts[0]}.{parts[1]}.{parts[2]}.xxx"
    if ":" in s:
        segs = s.split(":")
        return ":".join(segs[:3]) + "::xxxx"
    return "node-***.proxy"


def proxy_line(p: dict) -> str:
    return f"{p['host']}:{p['port']}:{p['username']}:{p['password']}"


def proxy_url(p: dict, scheme: str = "socks5h") -> str:
    """Build DNS-safe proxy URL (socks5h:// or http:// — NEVER local-DNS socks5://)."""
    safe_scheme = "http" if scheme == "http" else "socks5h"
    user = quote(str(p["username"]), safe="")
    pwd = quote(str(p["password"]), safe="")
    host = f"[{p['host']}]" if ":" in str(p["host"]) else str(p["host"])
    return f"{safe_scheme}://{user}:{pwd}@{host}:{p['port']}"


def proxy_http_url(p: dict) -> str:
    return proxy_url(p, scheme="http")


def bind_customer_credentials(proxy: dict, *, custom_host: str = "") -> dict:
    """Bind verified upstream proxy into final customer delivery credentials."""
    bound = dict(proxy)
    if custom_host.strip():
        bound["host"] = custom_host.strip()
    return bound


def parse_proxy_line(line: str) -> tuple[str, int, str, str] | None:
    """Parse 'host:port:user:pass'. Password may itself contain ':'."""
    parts = line.strip().split(":", 3)
    if len(parts) != 4:
        return None
    host, port_s, user, pwd = (p.strip() for p in parts)
    if not host or not user or not pwd or not port_s.isdigit():
        return None
    port = int(port_s)
    if not 1 <= port <= 65535:
        return None
    if len(host) > 255 or len(user) > 255 or len(pwd) > 255 or " " in host:
        return None
    return host, port, user, pwd
