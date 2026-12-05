"""Client for the LUXURY SOCKS "Exclusive Proxy" API.

Every response looks like {"status": bool, "data": ..., "msg": str|null}.
Rate limit is 60 requests / 60 s: on HTTP 429 we wait for Retry-After and retry.
The API key is only sent in the Authorization header and is never logged.
"""
from __future__ import annotations

import asyncio
import logging
import time
from decimal import Decimal, InvalidOperation
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

PRICE_CACHE_SECONDS = 300
MAX_RETRY_AFTER = 65  # never sleep longer than this for one 429
MAX_429_RETRIES = 3


class ProviderError(Exception):
    """Provider call failed. `low_balance`: our provider balance is too low.
    `uncertain`: a POST may or may not have been executed (timeout / network error)."""

    def __init__(self, msg: str, *, low_balance: bool = False, uncertain: bool = False) -> None:
        super().__init__(msg)
        self.msg = msg
        self.low_balance = low_balance
        self.uncertain = uncertain


class ProviderClient:
    def __init__(self, base_url: str, api_key: str, timeout: int = 20) -> None:
        self._base = base_url.rstrip("/")
        self._key = api_key
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._price_cache: dict[tuple[int, int], tuple[float, Decimal]] = {}

    @property
    def enabled(self) -> bool:
        return bool(self._key)

    async def _request(
        self, method: str, path: str, *, params: dict | None = None, body: dict | None = None
    ) -> Any:
        if not self.enabled:
            raise ProviderError("PROVIDER_API_KEY is not set")
        url = f"{self._base}{path}"
        headers = {"Authorization": f"Bearer {self._key}", "Accept": "application/json"}
        is_write = method != "GET"
        attempt = 0
        while True:
            try:
                async with aiohttp.ClientSession(timeout=self._timeout) as session:
                    async with session.request(method, url, params=params, json=body, headers=headers) as resp:
                        if resp.status == 429 and attempt < MAX_429_RETRIES:
                            attempt += 1
                            try:
                                wait = float(resp.headers.get("Retry-After", "5"))
                            except ValueError:
                                wait = 5.0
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
                raise ProviderError(f"Provider returned HTTP {status} with an unreadable answer")
            if not payload.get("status"):
                msg = str(payload.get("msg") or f"HTTP {status}")
                raise ProviderError(msg, low_balance="balance" in msg.lower())
            return payload.get("data")

    # ---------------- endpoints ----------------
    async def me(self) -> dict:
        return await self._request("GET", "/me")

    async def search(
        self,
        *,
        country: str = "",
        region: str = "",
        city: str = "",
        isp: str = "",
        limit: int = 20,
    ) -> list[dict]:
        params: dict[str, Any] = {"limit": limit, "offset": 0}
        for key, value in (("country", country), ("region", region), ("city", city), ("isp", isp)):
            if value:
                params[key] = value
        data = await self._request("GET", "/search", params=params)
        return list((data or {}).get("results") or [])

    async def price(self, hours: int, score: int) -> Decimal:
        """Provider price in USD (cached for 5 minutes)."""
        key = (int(hours), int(score))
        hit = self._price_cache.get(key)
        if hit and time.monotonic() - hit[0] < PRICE_CACHE_SECONDS:
            return hit[1]
        data = await self._request("GET", "/price", params={"hours": key[0], "score": key[1]})
        try:
            value = Decimal(str(data))
        except InvalidOperation as exc:
            raise ProviderError("Provider returned an invalid price") from exc
        if value < 0:
            raise ProviderError("Provider returned an invalid price")
        self._price_cache[key] = (time.monotonic(), value)
        return value

    async def buy(self, proxy_id: str, hours: int) -> dict:
        data = await self._request("POST", "/buy", params={"proxy_id": proxy_id, "hours": int(hours)})
        if not isinstance(data, dict):
            raise ProviderError("Provider returned an invalid order", uncertain=True)
        return data

    async def order(self, order_id: int) -> dict:
        return await self._request("GET", f"/orders/{int(order_id)}")

    async def renew(self, order_id: int, hours: int) -> Any:
        return await self._request("POST", "/renew", params={"id_order": int(order_id), "hours": int(hours)})

    async def auto_refund(self, order_id: int, comment: str) -> Any:
        return await self._request("POST", "/auto_refund", body={"id_product": int(order_id), "comment": comment})
