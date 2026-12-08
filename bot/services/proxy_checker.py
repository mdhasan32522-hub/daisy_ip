"""Pre-delivery Proxy Guard verification & binding engine.

Uses `bot.proxy_guard` (100% strict live DNS/EDNS leak blocker, socks5:// hard-block,
proxy-side DNS socks5h:// or HTTP CONNECT verification, zero credential logging).
Runs blocking network probes inside `asyncio.to_thread` so the Telegram bot loop stays responsive.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

from bot.proxy_guard.config import ProxyConfig, SafeProxyError, parse_proxy_config, parse_proxy_line, redact_ip
from bot.proxy_guard.verifier import verify_proxy

logger = logging.getLogger(__name__)

# Block reasons that MUST fail even in Standard (relaxed hoster) mode
_HARD_BLOCK_REASONS = frozenset(
    {
        "proxy_auth_failed",
        "local_dns_scheme_blocked",
        "LOCAL_IP_LEAK",
        "LOCAL_DNS_LEAK",
        "LOCAL_EDNS_LEAK",
        "DNS_COUNTRY_MISMATCH",
        "proxy_error",
        "tls_error",
        "timeout",
        "connection_error",
        "unsupported_scheme",
    }
)


@dataclass(frozen=True)
class ProxyGuardReport:
    ok: bool
    scheme: str = "socks5h"
    exit_ip_redacted: str = ""
    exit_country: str = ""
    exit_isp: str = ""
    exit_asn: int | None = None
    dns_action: str = "SKIPPED"  # ALLOW | BLOCK | SKIPPED
    block_reasons: list[str] = field(default_factory=list)
    troubleshooting: list[str] = field(default_factory=list)
    latency_ms: int = 0

    def summary_badge(self) -> str:
        if not self.ok:
            return "❌ Blocked"
        if self.dns_action == "SKIPPED":
            return "✅ Active"
        parts = ["✅ Verified"]
        if self.exit_country:
            parts.append(self.exit_country)
        if self.exit_isp:
            parts.append(self.exit_isp[:28])
        parts.append("DNS Clean" if self.dns_action == "ALLOW" else "DNS Checked")
        return " · ".join(parts)


class ProxyChecker:
    def __init__(
        self,
        enabled: bool,
        test_url: str,
        timeout: int = 12,
        *,
        strict_dns: bool = True,
        dns_probes: int = 2,
    ) -> None:
        self.enabled = enabled
        self.test_url = test_url or "https://api.ipify.org?format=json"
        self.timeout = max(5, int(timeout))
        self.strict_dns = bool(strict_dns)
        self.dns_probes = max(1, min(int(dns_probes), 6))

    def _run_sync(
        self,
        proxy: dict[str, Any],
        *,
        strict_dns: bool,
        expected_country: str = "",
        checks: int = 1,
    ) -> ProxyGuardReport:
        if not self.enabled:
            return ProxyGuardReport(ok=True, scheme="socks5h", dns_action="SKIPPED")

        ip_url = self.test_url
        if not ip_url.startswith("https://"):
            ip_url = "https://api.ipify.org?format=json"
        timeout_pair = (float(min(self.timeout, 10)), float(self.timeout))

        last_report: ProxyGuardReport | None = None
        # Try socks5h:// (proxy-side DNS) first; fall back to http:// (HTTP CONNECT proxy-side DNS)
        # if the gateway only speaks HTTP. Local-DNS socks5:// is NEVER attempted.
        for scheme in ("socks5h", "http"):
            try:
                cfg = parse_proxy_config(
                    {
                        "scheme": scheme,
                        "host": str(proxy["host"]),
                        "port": int(proxy["port"]),
                        "username": str(proxy["username"]),
                        "password": str(proxy["password"]),
                    }
                )
            except SafeProxyError as exc:
                return ProxyGuardReport(
                    ok=False,
                    scheme=scheme,
                    dns_action="BLOCK",
                    block_reasons=[exc.code],
                    troubleshooting=[exc.message],
                )

            res = verify_proxy(
                cfg,
                mode="static",
                checks=checks,
                interval_seconds=0.0 if checks <= 1 else 2.0,
                dns_probes=self.dns_probes,
                run_dns_guard=True,
                timeout=timeout_pair,
                ip_check_url=ip_url,
                redact_output=True,
            )

            reasons = list(res.get("reasons") or [])
            hints = list(res.get("troubleshooting") or [])
            dns_info = res.get("dns_guard") if isinstance(res.get("dns_guard"), dict) else {}
            exit_prof = dns_info.get("exit_profile") if isinstance(dns_info.get("exit_profile"), dict) else {}

            exit_ip = str(exit_prof.get("ip") or "")
            if not exit_ip:
                exits = (res.get("metrics") or {}).get("unique_exits") or []
                exit_ip = str(exits[0]) if exits else ""
            exit_cc = str(exit_prof.get("country_code") or "").upper()
            exit_isp = str(exit_prof.get("isp") or exit_prof.get("org") or "")
            exit_asn = exit_prof.get("asn")
            dns_action = str(dns_info.get("action") or ("ALLOW" if res.get("allowed") else "BLOCK"))
            latency_ms = int(res.get("duration_ms") or 0)

            # Enforce expected country (e.g. US) if exit country was resolved
            if expected_country and exit_cc and exit_cc != expected_country.upper():
                if "EXIT_COUNTRY_MISMATCH" not in reasons:
                    reasons.append("EXIT_COUNTRY_MISMATCH")

            if strict_dns:
                ok = len(reasons) == 0 and bool(res.get("allowed"))
            else:
                # Standard guard: must have live exit IP, zero local IP/DNS/EDNS leaks, matching country
                has_live_exit = bool((res.get("metrics") or {}).get("unique_exits"))
                hard_fail = [r for r in reasons if r in _HARD_BLOCK_REASONS or r == "EXIT_COUNTRY_MISMATCH"]
                ok = has_live_exit and len(hard_fail) == 0

            report = ProxyGuardReport(
                ok=ok,
                scheme=scheme,
                exit_ip_redacted=exit_ip,
                exit_country=exit_cc,
                exit_isp=exit_isp,
                exit_asn=exit_asn if isinstance(exit_asn, int) else None,
                dns_action=dns_action,
                block_reasons=reasons,
                troubleshooting=hints,
                latency_ms=latency_ms,
            )
            if ok:
                return report

            last_report = report
            # Stop immediately on 407 auth failure (never retry invalid credentials!)
            if "proxy_auth_failed" in reasons:
                return report
            # Only fall back to http:// if socks5h failed at transport/proxy layer
            if not any(r in {"proxy_error", "connection_error", "timeout", "unsupported_scheme"} for r in reasons):
                return report

        return last_report or ProxyGuardReport(ok=False, dns_action="BLOCK", block_reasons=["proxy_error"])

    async def verify_and_bind(
        self,
        proxy: dict[str, Any],
        *,
        strict_dns: bool | None = None,
        expected_country: str = "",
        checks: int = 1,
    ) -> ProxyGuardReport:
        """Verify proxy connectivity + Strict Live DNS Leak Gate before binding customer credentials."""
        use_strict = self.strict_dns if strict_dns is None else bool(strict_dns)
        report = await asyncio.to_thread(
            self._run_sync,
            proxy,
            strict_dns=use_strict,
            expected_country=expected_country,
            checks=checks,
        )
        if not report.ok:
            logger.warning(
                "ProxyGuard BLOCKED %s:%s (scheme=%s, strict=%s): %s",
                redact_ip(str(proxy.get("host", ""))) if proxy.get("host") else "?",
                proxy.get("port"),
                report.scheme,
                use_strict,
                ",".join(report.block_reasons) or "unknown",
            )
        return report

    async def verify_raw_line(self, line: str, *, strict_dns: bool = True) -> ProxyGuardReport:
        """Admin diagnostic helper: parse a raw proxy line/URL and run ProxyGuard verification."""
        try:
            cfg: ProxyConfig = parse_proxy_line(line, default_scheme="socks5h")
        except SafeProxyError as exc:
            return ProxyGuardReport(
                ok=False,
                dns_action="BLOCK",
                block_reasons=[exc.code],
                troubleshooting=[exc.message],
            )
        proxy = {
            "host": cfg.host,
            "port": cfg.port,
            "username": cfg.username,
            "password": cfg.password,
        }
        return await asyncio.to_thread(
            self._run_sync,
            proxy,
            strict_dns=strict_dns,
            checks=2,
        )

    async def check(self, proxy: dict[str, Any], *, strict_dns: bool | None = None) -> bool:
        """Boolean compatibility wrapper around verify_and_bind."""
        report = await self.verify_and_bind(proxy, strict_dns=strict_dns)
        return report.ok
