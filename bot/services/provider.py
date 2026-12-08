"""Client for the upstream Short-Term Residential (24h) proxy provider API.

Endpoints (configured via PROVIDER_API_BASE):
- POST /api/SysLogin/Login             -> obtain Bearer token (email + password)
- GET  /api/SysLogin/GetUserInfo       -> account balance & short-term IP quota
- POST /api/Location/SearchUserShort   -> available countries & states for short-term IPs
- POST /api/UserShort/GenerateIps      -> generate 24h short-term residential proxy IPs

Base cost per IP is fetched automatically from the provider's live short-term pricing page
(cached 1 hour), with an optional PROVIDER_UNIT_COST env override.
Secrets (password, Bearer token) are never logged.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlparse

import aiohttp

from bot.proxy_guard.retry_after import RetryAfterOutOfRange, retry_delay_ms
from bot.utils import parse_proxy_line

logger = logging.getLogger(__name__)

PRICE_CACHE_SECONDS = 3600
LOCATIONS_CACHE_SECONDS = 300
DEFAULT_SHORT_UNIT_COST = Decimal("0.10")
MAX_RETRY_AFTER = 65
MAX_429_RETRIES = 3

_TIER_RE = re.compile(r"(\d[\d,]*)\s*IPs\s*\$([0-9.]+)\s*/IP\s*Total:\s*\$([0-9,.]+)")

_COUNTRY_ALIASES: dict[str, str] = {
    "US": "US", "USA": "US", "UNITED STATES": "US", "AMERICA": "US",
    "UK": "GB", "GB": "GB", "UNITED KINGDOM": "GB", "BRITAIN": "GB", "ENGLAND": "GB",
    "CA": "CA", "CANADA": "CA",
    "DE": "DE", "GERMANY": "DE",
    "FR": "FR", "FRANCE": "FR",
    "NL": "NL", "NETHERLANDS": "NL", "HOLLAND": "NL",
    "AU": "AU", "AUSTRALIA": "AU",
    "JP": "JP", "JAPAN": "JP",
    "SG": "SG", "SINGAPORE": "SG",
    "HK": "HK", "HONG KONG": "HK",
    "TW": "TW", "TAIWAN": "TW",
    "KR": "KR", "SOUTH KOREA": "KR", "KOREA": "KR",
    "IN": "IN", "INDIA": "IN",
    "BR": "BR", "BRAZIL": "BR",
    "MX": "MX", "MEXICO": "MX",
    "IT": "IT", "ITALY": "IT",
    "ES": "ES", "SPAIN": "ES",
    "PL": "PL", "POLAND": "PL",
    "SE": "SE", "SWEDEN": "SE",
    "CH": "CH", "SWITZERLAND": "CH",
    "NO": "NO", "NORWAY": "NO",
    "FI": "FI", "FINLAND": "FI",
    "DK": "DK", "DENMARK": "DK",
    "IE": "IE", "IRELAND": "IE",
    "AT": "AT", "AUSTRIA": "AT",
    "BE": "BE", "BELGIUM": "BE",
    "CZ": "CZ", "CZECHIA": "CZ", "CZECH REPUBLIC": "CZ",
    "PT": "PT", "PORTUGAL": "PT",
    "RO": "RO", "ROMANIA": "RO",
    "TR": "TR", "TURKEY": "TR",
    "AE": "AE", "UAE": "AE", "UNITED ARAB EMIRATES": "AE",
    "IL": "IL", "ISRAEL": "IL",
    "TH": "TH", "THAILAND": "TH",
    "VN": "VN", "VIETNAM": "VN",
    "MY": "MY", "MALAYSIA": "MY",
    "ID": "ID", "INDONESIA": "ID",
    "PH": "PH", "PHILIPPINES": "PH",
    "ZA": "ZA", "SOUTH AFRICA": "ZA",
    "AR": "AR", "ARGENTINA": "AR",
    "CL": "CL", "CHILE": "CL",
    "CO": "CO", "COLOMBIA": "CO",
    "UA": "UA", "UKRAINE": "UA",
    "RU": "RU", "RUSSIA": "RU",
    "BD": "BD", "BANGLADESH": "BD",
}


def normalize_country_code(raw: str) -> str:
    """Convert display country names like '🇺🇸 USA' or 'United States' into ISO-2 uppercase ('US')."""
    cleaned = re.sub(r"[^A-Za-z\s]", " ", raw or "").strip()
    cleaned = re.sub(r"\s+", " ", cleaned).upper()
    if not cleaned:
        return ""
    if cleaned in _COUNTRY_ALIASES:
        return _COUNTRY_ALIASES[cleaned]
    if len(cleaned) == 2 and cleaned.isalpha():
        return cleaned
    parts = cleaned.split()
    for p in parts:
        if p in _COUNTRY_ALIASES:
            return _COUNTRY_ALIASES[p]
    return cleaned[:2] if len(cleaned) >= 2 else cleaned


def normalize_state_code(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "", (raw or "").strip()).upper()
    return cleaned


class ProviderError(Exception):
    """Provider call failed. `low_balance`: account balance/quota too low.
    `uncertain`: a POST may or may not have been executed (timeout / network error)."""

    def __init__(self, msg: str, *, low_balance: bool = False, uncertain: bool = False) -> None:
        super().__init__(msg)
        self.msg = msg
        self.low_balance = low_balance
        self.uncertain = uncertain


def _is_auth_error(status: int, code: Any, msg: str) -> bool:
    if status in {401, 403}:
        return True
    if str(code) in {"401", "403"}:
        return True
    low = msg.lower()
    return any(k in low for k in ("unauthorized", "token", "login", "expired", "未登录", "登录"))


def _is_low_quota_error(msg: str) -> bool:
    low = msg.lower()
    return any(
        k in low
        for k in ("balance", "quota", "allowance", "insufficient", "not enough", "short", "余额", "不足", "次数")
    )


class ProviderClient:
    def __init__(
        self,
        base_url: str = "",
        api_key: str = "",
        timeout: int = 25,
        *,
        email: str = "",
        password: str = "",
        unit_cost_override: str = "",
        custom_host: str = "",
    ) -> None:
        self._base = (base_url or "").strip().rstrip("/")
        self._host = urlparse(self._base).netloc.lower() if self._base else ""
        self._token = api_key.strip()
        self._email = email.strip()
        self._password = password.strip()
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._custom_host = custom_host.strip()
        self._unit_cost_override: Decimal | None = None
        if unit_cost_override:
            try:
                val = Decimal(unit_cost_override.strip())
                if val.is_finite() and val > 0:
                    self._unit_cost_override = val
            except InvalidOperation:
                logger.warning("Ignoring invalid PROVIDER_UNIT_COST=%r", unit_cost_override)
        self._login_lock = asyncio.Lock()
        self._price_cache: tuple[float, Decimal, list[tuple[str, Decimal, str]]] | None = None
        self._loc_cache: tuple[float, list[dict]] | None = None

    @property
    def enabled(self) -> bool:
        return bool(self._base and (self._token or (self._email and self._password)))

    @property
    def base_url(self) -> str:
        return self._base

    @property
    def custom_host(self) -> str:
        return self._custom_host

    def _clean_msg(self, msg: str) -> str:
        """Mask upstream hostname if the provider echoes it inside an error message."""
        if not msg or not self._host:
            return msg
        return re.sub(re.escape(self._host), "provider", msg, flags=re.I)

    async def _login(self) -> str:
        if not self._base or not (self._email and self._password):
            raise ProviderError("Provider credentials not configured")
        url = f"{self._base}/api/SysLogin/Login"
        body = {"email": self._email, "loginType": "pwd", "passWord": self._password}
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        try:
            async with aiohttp.ClientSession(timeout=self._timeout) as session:
                async with session.post(url, json=body, headers=headers) as resp:
                    status = resp.status
                    try:
                        payload = await resp.json(content_type=None)
                    except (aiohttp.ContentTypeError, ValueError):
                        payload = None
        except (asyncio.TimeoutError, aiohttp.ClientError, OSError) as exc:
            logger.warning("Provider login failed: %r", exc)
            raise ProviderError("Provider login endpoint is not reachable") from exc

        if not isinstance(payload, dict):
            raise ProviderError(f"Provider login returned HTTP {status} with unreadable response")
        code = payload.get("code")
        if status >= 400 or (code is not None and int(code) != 200):
            msg = self._clean_msg(str(payload.get("message") or payload.get("msg") or f"HTTP {status}"))
            raise ProviderError(f"Provider login failed: {msg}")
        token = str((payload.get("body") or {}).get("token") or "").strip()
        if not token:
            raise ProviderError("Provider login succeeded without returning a token")
        self._token = token
        return token

    async def _ensure_token(self, *, stale_token: str | None = None) -> str:
        if self._token and self._token != stale_token:
            return self._token
        async with self._login_lock:
            if self._token and self._token != stale_token:
                return self._token
            return await self._login()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        body: dict | None = None,
        auth: bool = True,
    ) -> Any:
        if not self.enabled:
            raise ProviderError("Provider credentials are not configured")

        url = f"{self._base}{path}"
        is_write = method.upper() != "GET"
        refreshed = False
        attempt = 0

        while True:
            headers = {"Accept": "application/json"}
            if body is not None:
                headers["Content-Type"] = "application/json"
            token = ""
            if auth:
                token = await self._ensure_token()
                headers["Authorization"] = f"Bearer {token}"

            try:
                async with aiohttp.ClientSession(timeout=self._timeout) as session:
                    async with session.request(method, url, params=params, json=body, headers=headers) as resp:
                        if resp.status == 429 and attempt < MAX_429_RETRIES:
                            attempt += 1
                            try:
                                delay_ms = retry_delay_ms(resp.headers.get("Retry-After"), fallback_ms=5_000)
                                wait = delay_ms / 1000.0
                            except RetryAfterOutOfRange:
                                wait = float(MAX_RETRY_AFTER)
                            wait = min(max(wait, 1.0), MAX_RETRY_AFTER)
                            logger.warning("Provider rate limit (429), waiting %.0fs", wait)
                            await asyncio.sleep(wait)
                            continue
                        status = resp.status
                        try:
                            payload = await resp.json(content_type=None)
                        except (aiohttp.ContentTypeError, ValueError):
                            payload = None
            except (asyncio.TimeoutError, aiohttp.ClientError, OSError) as exc:
                logger.warning("Provider %s %s failed: %r", method, path, exc)
                raise ProviderError("Provider is not reachable", uncertain=is_write) from exc

            if not isinstance(payload, dict):
                if auth and status in {401, 403} and not refreshed and self._email and self._password:
                    refreshed = True
                    await self._ensure_token(stale_token=token)
                    continue
                raise ProviderError(f"Provider returned HTTP {status} with an unreadable answer", uncertain=is_write and status >= 500)

            code = payload.get("code")
            msg = self._clean_msg(str(payload.get("message") or payload.get("msg") or f"HTTP {status}"))
            ok = status < 400 and (code is None or str(code) in {"200", "0", "True", "true"})
            if not ok:
                if auth and not refreshed and self._email and self._password and _is_auth_error(status, code, msg):
                    refreshed = True
                    logger.info("Provider Bearer token expired; refreshing login token")
                    await self._ensure_token(stale_token=token)
                    continue
                raise ProviderError(msg, low_balance=_is_low_quota_error(msg))

            return payload.get("body") if "body" in payload else payload.get("data")

    # ---------------- account & balance ----------------
    async def me(self) -> dict:
        body = await self._request("GET", "/api/SysLogin/GetUserInfo")
        body = body if isinstance(body, dict) else {}
        info = body.get("userInfo") if isinstance(body.get("userInfo"), dict) else {}
        return {
            "id_user": body.get("userId"),
            "nickname": body.get("userName") or info.get("name") or info.get("email") or "",
            "email": info.get("email") or "",
            "balance": info.get("usdtBalance", 0),
            "short_nums": int(info.get("shortNums") or 0),
            "raw": body,
        }

    # ---------------- live automatic base cost ----------------
    async def fetch_pricing_tiers(self, *, force: bool = False) -> tuple[Decimal, list[tuple[str, Decimal, str]]]:
        """Auto-fetch live Short-Term Residential per-IP base cost from provider pricing page."""
        if not force and self._price_cache and (time.monotonic() - self._price_cache[0] < PRICE_CACHE_SECONDS):
            return self._price_cache[1], self._price_cache[2]

        tiers: list[tuple[str, Decimal, str]] = []
        if self._base:
            url = f"{self._base}/pricing/short-term-residential-ip"
            try:
                async with aiohttp.ClientSession(timeout=self._timeout) as session:
                    async with session.get(url, headers={"User-Agent": "Mozilla/5.0"}) as resp:
                        if resp.status == 200:
                            raw = await resp.text(errors="ignore")
                            cleaned = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
                            text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", cleaned)))
                            for ips, unit_str, total_str in _TIER_RE.findall(text):
                                try:
                                    unit_dec = Decimal(unit_str)
                                    if unit_dec > 0:
                                        tiers.append((ips, unit_dec, total_str))
                                except InvalidOperation:
                                    continue
            except (asyncio.TimeoutError, aiohttp.ClientError, OSError) as exc:
                logger.warning("Could not fetch provider live short-term pricing page: %r", exc)

        # Starter tier is the safest automatic upper-bound base cost so we never sell at a loss.
        auto_cost = tiers[0][1] if tiers else DEFAULT_SHORT_UNIT_COST
        self._price_cache = (time.monotonic(), auto_cost, tiers)
        return auto_cost, tiers

    async def price(self, hours: int = 24, score: int = 0, *, force: bool = False) -> Decimal:
        """Per-IP provider base cost in USD (auto-fetched from provider, or overridden via env)."""
        del hours, score
        if self._unit_cost_override is not None:
            return self._unit_cost_override
        auto_cost, _ = await self.fetch_pricing_tiers(force=force)
        return auto_cost

    # ---------------- live location inventory ----------------
    @staticmethod
    def _normalize_locations(raw: Any) -> list[dict]:
        """Normalize /api/Location/SearchUserShort response into [{code, name, states: [{code, name}]}]."""
        items: list[Any] = []
        if isinstance(raw, list):
            items = raw
        elif isinstance(raw, dict):
            for key in ("list", "items", "countries", "rows", "data", "records"):
                if isinstance(raw.get(key), list):
                    items = raw[key]
                    break
        out: list[dict] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            code = str(
                item.get("value")
                or item.get("countryCode")
                or item.get("CountryCode")
                or item.get("code")
                or item.get("Code")
                or ""
            ).strip().upper()
            name = str(
                item.get("label")
                or item.get("countryName")
                or item.get("CountryName")
                or item.get("name")
                or item.get("Name")
                or code
            ).strip()
            if not code:
                continue
            raw_states = (
                item.get("states")
                or item.get("States")
                or item.get("stateList")
                or item.get("StateList")
                or item.get("children")
                or item.get("provinces")
                or []
            )
            states: list[dict] = []
            if isinstance(raw_states, list):
                for st in raw_states:
                    if isinstance(st, str):
                        sc = st.strip().upper()
                        if sc:
                            states.append({"code": sc, "name": sc})
                    elif isinstance(st, dict):
                        sc = str(
                            st.get("value")
                            or st.get("stateCode")
                            or st.get("StateCode")
                            or st.get("code")
                            or st.get("Code")
                            or ""
                        ).strip().upper()
                        sn = str(
                            st.get("label")
                            or st.get("stateName")
                            or st.get("StateName")
                            or st.get("name")
                            or st.get("Name")
                            or sc
                        ).strip()
                        if sc:
                            states.append({"code": sc, "name": sn})
            weight_raw = item.get("weight")
            try:
                weight = int(weight_raw) if weight_raw is not None else 999999
            except (TypeError, ValueError):
                weight = 999999
            out.append({"code": code, "name": name, "states": states, "weight": weight})
        out.sort(key=lambda x: (x["weight"], x["code"]))
        return out

    async def locations(self, *, force: bool = False) -> list[dict]:
        """Fetch live short-term residential locations from provider (cached 5 min)."""
        if not self.enabled:
            return []
        if not force and self._loc_cache and (time.monotonic() - self._loc_cache[0] < LOCATIONS_CACHE_SECONDS):
            return self._loc_cache[1]
        try:
            data = await self._request("POST", "/api/Location/SearchUserShort", body={})
        except ProviderError as exc:
            logger.info("Provider location inventory lookup unavailable: %s", exc.msg)
            return []
        normalized = self._normalize_locations(data)
        self._loc_cache = (time.monotonic(), normalized)
        return normalized

    async def check_location_available(self, country: str, state: str = "") -> tuple[bool | None, list[dict]]:
        """Check whether country (+ optional state) exists in the provider's live short-term inventory.
        Returns (True/False, locations). Returns (None, []) if inventory endpoint is unavailable."""
        locs = await self.locations()
        if not locs:
            return None, []
        cc = normalize_country_code(country)
        sc = normalize_state_code(state)
        for entry in locs:
            if entry["code"] == cc:
                if not sc:
                    return True, locs
                states = entry.get("states") or []
                if not states:
                    # Endpoint returned country-level only; allow GenerateIps to validate state
                    return True, locs
                return any(s["code"] == sc or s["name"].upper() == sc for s in states), locs
        return False, locs

    # ---------------- short-term residential generation ----------------
    async def generate_short(self, country: str, state: str = "", count: int = 1) -> dict:
        """Generate 24h short-term residential proxies via POST /api/UserShort/GenerateIps."""
        cc = normalize_country_code(country)
        if not cc:
            raise ProviderError(f"Invalid country code: {country!r}")
        payload: dict[str, Any] = {"CountryCode": cc, "Count": max(1, min(int(count), 100))}
        sc = normalize_state_code(state)
        if sc:
            payload["StateCode"] = sc

        data = await self._request("POST", "/api/UserShort/GenerateIps", body=payload)
        if not isinstance(data, dict):
            raise ProviderError("Provider returned an invalid proxy generation response", uncertain=True)

        raw_list = data.get("proxyList") or []
        failed_list = data.get("failedList") or []
        request_count = int(data.get("requestCount") or count)
        failed_count = int(data.get("failedCount") or 0)

        proxies: list[dict] = []
        for entry in raw_list:
            parsed = parse_proxy_line(str(entry))
            if parsed is None:
                logger.warning("Skipping unparseable provider proxy line")
                continue
            host, port, username, password = parsed
            proxies.append({"host": host, "port": port, "username": username, "password": password})

        return {
            "proxies": proxies,
            "request_count": request_count,
            "failed_count": failed_count,
            "failed_list": failed_list,
        }
