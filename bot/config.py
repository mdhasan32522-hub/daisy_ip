"""Configuration loaded from environment / .env file."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    return int(raw) if raw else default


def _float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    return float(raw) if raw else default


@dataclass(frozen=True)
class Config:
    bot_token: str
    admin_ids: frozenset[int]
    currency: str
    bkash_number: str
    nagad_number: str
    usdt_trc20_address: str
    usdt_bep20_address: str
    support_username: str
    default_lang: str
    timezone: str
    db_path: str
    log_file: str
    log_level: str
    proxy_check_enabled: bool
    proxy_check_url: str
    proxy_check_timeout: int
    max_proxy_checks: int
    rate_limit_seconds: float
    proxy_guard_mode: str = "balanced"  # balanced (fraud-safe <=20%) | low | strict
    proxy_guard_dns_probes: int = 2
    # Upstream short-term residential (24h) proxy provider
    provider_api_base: str = ""
    provider_email: str = ""
    provider_password: str = field(default="", repr=False)  # secret: never log
    provider_api_key: str = field(default="", repr=False)  # secret: optional static Bearer token
    provider_unit_cost: str = ""  # optional USD override; empty = auto-fetch live from provider
    provider_custom_host: str = ""  # optional CNAME hostname override
    provider_timeout: int = 25
    # OpenAI-compatible AI model gateway
    ai_gateway_base: str = ""
    ai_gateway_api_key: str = field(default="", repr=False)  # secret: never log
    ai_gateway_model: str = ""
    ai_gateway_timeout: int = 25

    def payment_target(self, method: str) -> str:
        return {
            "bkash": self.bkash_number,
            "nagad": self.nagad_number,
            "usdt": self.usdt_trc20_address,
            "usdt_bep20": self.usdt_bep20_address,
        }.get(method, "")


def load_config() -> Config:
    load_dotenv()

    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("BOT_TOKEN is not set (see .env.example)")

    admin_ids: set[int] = set()
    for part in os.getenv("ADMIN_IDS", "").replace(" ", "").split(","):
        if part:
            if not part.lstrip("-").isdigit():
                raise RuntimeError(f"ADMIN_IDS contains a non-numeric value: {part!r}")
            admin_ids.add(int(part))
    if not admin_ids:
        raise RuntimeError("ADMIN_IDS is empty - add at least one Telegram user ID")

    tz = os.getenv("TIMEZONE", "Asia/Dhaka").strip() or "Asia/Dhaka"
    try:
        ZoneInfo(tz)
    except ZoneInfoNotFoundError as exc:
        raise RuntimeError(f"Unknown TIMEZONE: {tz}") from exc

    lang = os.getenv("DEFAULT_LANG", "en").strip().lower()
    if lang not in {"en", "ru"}:
        lang = "en"

    pg_mode = os.getenv("PROXY_GUARD_MODE", "").strip().lower()
    if pg_mode not in {"balanced", "low", "strict"}:
        pg_mode = "strict" if _bool("PROXY_GUARD_STRICT_DNS", False) else "balanced"

    return Config(
        bot_token=token,
        admin_ids=frozenset(admin_ids),
        currency=os.getenv("CURRENCY", "BDT").strip() or "BDT",
        bkash_number=os.getenv("BKASH_NUMBER", "").strip(),
        nagad_number=os.getenv("NAGAD_NUMBER", "").strip(),
        usdt_trc20_address=os.getenv("USDT_TRC20_ADDRESS", "").strip(),
        usdt_bep20_address=os.getenv("USDT_BEP20_ADDRESS", "").strip(),
        support_username=os.getenv("SUPPORT_USERNAME", "").strip().lstrip("@"),
        default_lang=lang,
        timezone=tz,
        db_path=os.getenv("DB_PATH", "data/bot.db").strip(),
        log_file=os.getenv("LOG_FILE", "logs/bot.log").strip(),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
        proxy_check_enabled=_bool("PROXY_CHECK_ENABLED", True),
        proxy_check_url=os.getenv("PROXY_CHECK_URL", "https://api.ipify.org?format=json").strip(),
        proxy_check_timeout=_int("PROXY_CHECK_TIMEOUT", 12),
        max_proxy_checks=max(1, _int("MAX_PROXY_CHECKS", 5)),
        rate_limit_seconds=_float("RATE_LIMIT_SECONDS", 0.7),
        proxy_guard_mode=pg_mode,
        proxy_guard_dns_probes=max(1, min(_int("PROXY_GUARD_DNS_PROBES", 2), 6)),
        provider_api_base=os.getenv("PROVIDER_API_BASE", "").strip().rstrip("/"),
        provider_email=os.getenv("PROVIDER_EMAIL", "").strip(),
        provider_password=os.getenv("PROVIDER_PASSWORD", "").strip(),
        provider_api_key=os.getenv("PROVIDER_TOKEN", "").strip(),
        provider_unit_cost=os.getenv("PROVIDER_UNIT_COST", "").strip(),
        provider_custom_host=os.getenv("PROVIDER_CUSTOM_HOST", "").strip(),
        provider_timeout=max(5, _int("PROVIDER_TIMEOUT", 25)),
        ai_gateway_base=os.getenv("AI_GATEWAY_BASE", "").strip().rstrip("/"),
        ai_gateway_api_key=os.getenv("AI_GATEWAY_API_KEY", "").strip(),
        ai_gateway_model=os.getenv("AI_GATEWAY_MODEL", "").strip(),
        ai_gateway_timeout=max(5, _int("AI_GATEWAY_TIMEOUT", 25)),
    )
