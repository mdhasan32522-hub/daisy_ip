"""OpenAI-compatible AI Model Gateway helper for smart proxy matching & fallback suggestions.

- Calls POST {base_url}/v1/chat/completions (OpenAI-compatible) using aiohttp.
- Strictly validates every suggested product_id against the real active shop catalog (zero hallucination).
- Always falls back cleanly to deterministic matching if AI Gateway is disabled or unreachable.
- The AI API key is sent only in Authorization header and is never logged.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

import aiohttp

from bot.services.provider import normalize_country_code, normalize_state_code

logger = logging.getLogger(__name__)

_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.S)

_US_STATE_CODES = frozenset(
    {
        "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
        "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
        "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
        "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
        "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC",
    }
)


@dataclass(frozen=True)
class AiSuggestion:
    is_proxy_request: bool = True
    exact_product_id: int | None = None
    suggested_product_ids: list[int] = field(default_factory=list)
    reason: str = ""
    used_ai: bool = False


def _compact_products(products: list[dict], currency: str) -> list[dict]:
    out = []
    for p in products[:40]:
        out.append(
            {
                "id": int(p["id"]),
                "name": str(p["name"]),
                "country": str(p["country"]),
                "country_code": normalize_country_code(str(p["country"])),
                "state": str(p.get("region") or ""),
                "source": str(p.get("source") or "stock"),
                "hours": int(p.get("duration_hours") or int(p.get("duration_days") or 1) * 24),
                "price_minor": int(p.get("price") or 0),
                "currency": currency,
            }
        )
    return out


def _compact_locations(locations: list[dict]) -> list[dict]:
    out = []
    for loc in locations[:40]:
        states = [s["code"] for s in (loc.get("states") or [])[:25]]
        out.append({"code": loc["code"], "name": loc.get("name", loc["code"]), "states": states})
    return out


def _deterministic_alternatives(failed_product: dict, products: list[dict], limit: int = 3) -> list[int]:
    """Fallback ranking when AI Gateway is disabled or times out (US-only focus)."""
    failed_id = int(failed_product["id"])
    candidates = [
        p
        for p in products
        if int(p["id"]) != failed_id
        and int(p.get("stock") or 0) > 0
        and normalize_country_code(str(p.get("country") or "")) == "US"
    ]

    def _rank(p: dict) -> tuple[int, int]:
        no_state_filter = 0 if not (p.get("region") or "") else 1
        price = int(p.get("price") or 0)
        return (no_state_filter, price)

    candidates.sort(key=_rank)
    return [int(p["id"]) for p in candidates[:limit]]


class AiMatcher:
    def __init__(
        self,
        base_url: str = "",
        api_key: str = "",
        model: str = "",
        timeout: int = 25,
    ) -> None:
        self._base = (base_url or "").strip().rstrip("/")
        self._key = api_key.strip()
        self._model = (model or "").strip()
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    @property
    def enabled(self) -> bool:
        return bool(self._base and self._key and self._model)

    async def _chat_json(self, system_prompt: str, user_prompt: str) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        url = f"{self._base}/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.1,
            "max_tokens": 350,
        }
        for attempt in range(2):
            try:
                async with aiohttp.ClientSession(timeout=self._timeout) as session:
                    async with session.post(url, json=payload, headers=headers) as resp:
                        if resp.status != 200:
                            logger.warning("AI Gateway returned HTTP %s", resp.status)
                            return None
                        data = await resp.json(content_type=None)
                content = (
                    (data.get("choices") or [{}])[0]
                    .get("message", {})
                    .get("content", "")
                )
                if not content:
                    return None
                match = _JSON_BLOCK_RE.search(content)
                if not match:
                    return None
                parsed = json.loads(match.group(0))
                return parsed if isinstance(parsed, dict) else None
            except (asyncio.TimeoutError, aiohttp.ClientError, OSError, ValueError, KeyError, IndexError) as exc:
                logger.info("AI Gateway call attempt %s failed: %r", attempt + 1, exc)
                if attempt == 0:
                    await asyncio.sleep(1.0)
                    continue
                return None
        return None

    async def match_user_request(
        self,
        user_text: str,
        products: list[dict],
        live_locations: list[dict],
        lang: str,
        currency: str,
    ) -> AiSuggestion | None:
        """Understand a customer's free-text proxy request (e.g. 'US California 24h proxy')
        and match it against real shop products + provider live inventory."""
        if not self.enabled or not products or not user_text.strip():
            return None

        us_products = [
            p
            for p in products
            if int(p.get("stock") or 0) > 0 and normalize_country_code(str(p.get("country") or "")) == "US"
        ]
        valid_ids = {int(p["id"]) for p in us_products}
        if not valid_ids:
            return None

        lang_name = "Russian" if lang == "ru" else "English"
        system_prompt = (
            "You are a USA-only proxy shop routing assistant. This shop ONLY sells United States (US) proxies. "
            "NEVER suggest or mention any country outside the United States.\n"
            "Given a customer's message and the shop's REAL available US products list:\n"
            "1) Is the message asking to find/buy a proxy? (set is_proxy_request=false for greetings or unrelated chat)\n"
            "2) If a US city is mentioned (e.g., Los Angeles, Miami, Chicago, Houston), map it to the matching US state.\n"
            "3) Pick exact_product_id ONLY if an available US product matches the requested US state/location.\n"
            "4) Otherwise pick up to 3 closest available US product IDs from available_products in suggested_product_ids.\n"
            "5) Write a very short 1-sentence reason in "
            f"{lang_name} (no HTML tags, max 140 chars).\n"
            "NEVER invent product IDs. Reply with JSON ONLY:\n"
            '{"is_proxy_request": true, "exact_product_id": null, "suggested_product_ids": [1, 2], "reason": "..."}'
        )
        us_locs = [loc for loc in live_locations if loc.get("code") == "US"]
        user_payload = {
            "customer_message": user_text[:300],
            "available_products": _compact_products(us_products, currency),
            "provider_live_locations": _compact_locations(us_locs),
        }
        parsed = await self._chat_json(system_prompt, json.dumps(user_payload, ensure_ascii=False))
        if not parsed:
            return None

        if not parsed.get("is_proxy_request"):
            return AiSuggestion(is_proxy_request=False, used_ai=True)

        exact_raw = parsed.get("exact_product_id")
        exact_id = int(exact_raw) if isinstance(exact_raw, int) and exact_raw in valid_ids else None

        sugg_ids: list[int] = []
        for item in parsed.get("suggested_product_ids") or []:
            if isinstance(item, int) and item in valid_ids and item != exact_id and item not in sugg_ids:
                sugg_ids.append(item)
            if len(sugg_ids) >= 3:
                break

        reason = str(parsed.get("reason") or "").strip()[:180]
        if exact_id is None and not sugg_ids:
            return None
        return AiSuggestion(
            is_proxy_request=True,
            exact_product_id=exact_id,
            suggested_product_ids=sugg_ids,
            reason=reason,
            used_ai=True,
        )

    async def suggest_alternatives(
        self,
        failed_product: dict,
        products: list[dict],
        live_locations: list[dict],
        lang: str,
        currency: str,
    ) -> AiSuggestion:
        """When an exact location-filtered proxy is unavailable at the provider, recommend the
        closest real available products (AI-powered with deterministic fallback)."""
        failed_id = int(failed_product["id"])
        valid_products = [
            p
            for p in products
            if int(p["id"]) != failed_id
            and int(p.get("stock") or 0) > 0
            and normalize_country_code(str(p.get("country") or "")) == "US"
        ]
        valid_ids = {int(p["id"]) for p in valid_products}

        if not valid_ids:
            return AiSuggestion(is_proxy_request=True, suggested_product_ids=[], reason="", used_ai=False)

        if self.enabled:
            lang_name = "Russian" if lang == "ru" else "English"
            system_prompt = (
                "A customer tried to buy a US proxy for a specific state/location, but that exact location is "
                "currently unavailable. This shop ONLY sells United States (US) proxies — NEVER suggest any other country. "
                "Pick up to 3 closest REAL US alternatives from available_products (prefer nearby US states or random US). "
                f"Write a short 1-sentence helpful note in {lang_name} (no HTML tags, max 140 chars). "
                "NEVER invent IDs. Reply with JSON ONLY:\n"
                '{"suggested_product_ids": [2, 3], "reason": "..."}'
            )
            us_locs = [loc for loc in live_locations if loc.get("code") == "US"]
            user_payload = {
                "unavailable_product": {
                    "id": failed_id,
                    "name": str(failed_product.get("name") or ""),
                    "country": "US",
                    "country_code": "US",
                    "state": normalize_state_code(str(failed_product.get("region") or "")),
                },
                "available_products": _compact_products(valid_products, currency),
                "provider_live_locations": _compact_locations(us_locs),
            }
            parsed = await self._chat_json(system_prompt, json.dumps(user_payload, ensure_ascii=False))
            if parsed:
                sugg_ids: list[int] = []
                for item in parsed.get("suggested_product_ids") or []:
                    if isinstance(item, int) and item in valid_ids and item not in sugg_ids:
                        sugg_ids.append(item)
                    if len(sugg_ids) >= 3:
                        break
                if sugg_ids:
                    return AiSuggestion(
                        is_proxy_request=True,
                        suggested_product_ids=sugg_ids,
                        reason=str(parsed.get("reason") or "").strip()[:180],
                        used_ai=True,
                    )

        fallback_ids = _deterministic_alternatives(failed_product, products, limit=3)
        return AiSuggestion(
            is_proxy_request=True,
            suggested_product_ids=fallback_ids,
            reason="",
            used_ai=False,
        )

    async def ping(self) -> tuple[bool, str]:
        """Quick live health check against the AI Gateway."""
        if not self.enabled:
            return False, "AI Gateway is not configured"
        res = await self._chat_json(
            'Reply with JSON ONLY: {"ok": true}',
            "Ping",
        )
        if res and res.get("ok"):
            return True, "AI Gateway responded OK"
        return False, "AI Gateway did not return a valid response"

    async def review_catalog_sync(
        self,
        api_products: list[dict],
        live_locations: list[dict],
        quota: int,
        base_cost: str,
    ) -> dict[str, Any] | None:
        """Ask the AI gateway during periodic catalog sync to summarize USA stock health and
        optionally suggest high-demand US states not yet listed (NEVER non-US countries)."""
        if not self.enabled:
            return None
        us_available = any(loc.get("code") == "US" for loc in live_locations)
        us_products = [
            {
                "id": int(p["id"]),
                "name": str(p["name"]),
                "state": normalize_state_code(str(p.get("region") or "")),
                "active": bool(p.get("is_active")),
            }
            for p in api_products[:40]
            if normalize_country_code(str(p.get("country") or "")) == "US"
        ]
        existing_states = {p["state"] for p in us_products if p["state"]}

        system_prompt = (
            "You are an automated proxy catalog sync agent for a USA-ONLY proxy shop. "
            "NEVER suggest or mention any country other than the United States (US). "
            "Review the US provider quota, base cost, US availability, and current US API products. "
            "Reply with JSON ONLY:\n"
            '{"summary": "short 1-sentence USA stock health note (max 150 chars)", '
            '"recommended_us_states": ["CA", "NY", "TX"]}\n'
            "In recommended_us_states, suggest up to 3 high-demand 2-letter US state codes (e.g. CA, NY, TX, FL, IL, WA, GA, NJ) "
            "that are NOT already in existing_us_states."
        )
        payload = {
            "provider_quota_ips": int(quota),
            "base_cost_usd": str(base_cost),
            "us_available": us_available,
            "shop_us_api_products": us_products,
            "existing_us_states": sorted(existing_states),
        }
        parsed = await self._chat_json(system_prompt, json.dumps(payload, ensure_ascii=False))
        if not parsed:
            return None
        recs: list[str] = []
        for code in parsed.get("recommended_us_states") or []:
            st = str(code).strip().upper()
            if st in _US_STATE_CODES and st not in existing_states and st not in recs:
                recs.append(st)
            if len(recs) >= 3:
                break
        return {
            "summary": str(parsed.get("summary") or "").strip()[:180],
            "recommended_us_states": recs,
        }
