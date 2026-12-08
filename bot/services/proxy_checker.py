"""Pre-delivery Proxy Guard verification & binding engine.

Uses `bot.proxy_guard` (live DNS/EDNS leak checker, socks5:// hard-block, proxy-side DNS
socks5h:// or HTTP CONNECT verification, zero credential logging).

Three configurable DNS guard levels (switchable live in /admin):
- `balanced` (default — Fraud-Score Safe <=20% target):
    BLOCKS: socks5://, 407, dead/timeout, LOCAL_IP_LEAK, LOCAL_DNS_LEAK, LOCAL_EDNS_LEAK,
            EXIT_COUNTRY_MISMATCH, DNS_COUNTRY_MISMATCH.
    ALLOWS: US residential IPs using US public/carrier DNS (DNS_HOSTER_MISMATCH / EDNS_HOSTER_MISMATCH).
- `low` (Zero Local Leak Only — maximum fill rate for residential/anycast DNS):
    BLOCKS: socks5://, 407, dead/timeout, LOCAL_IP_LEAK, LOCAL_DNS_LEAK, LOCAL_EDNS_LEAK,
            EXIT_COUNTRY_MISMATCH.
    ALLOWS: Anycast/cross-region DNS resolvers (DNS_COUNTRY_MISMATCH + DNS_HOSTER_MISMATCH).
- `strict` (100% Strict Authentic Hoster Match — fail-closed on every check).
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

from bot.proxy_guard.config import ProxyConfig, SafeProxyError, parse_proxy_config, parse_proxy_line, redact_ip
from bot.proxy_guard.verifier import verify_proxy

logger = logging.getLogger(__name__)

_LOW_BLOCK_REASONS = frozenset(
    {
        "proxy_auth_failed",
        "local_dns_scheme_blocked",
        "LOCAL_IP_LEAK",
        "LOCAL_DNS_LEAK",
        "LOCAL_EDNS_LEAK",
        "EXIT_COUNTRY_MISMATCH",
        "proxy_error",
        "tls_error",
        "timeout",
        "connection_error",
        "unsupported_scheme",
    }
)

_BALANCED_BLOCK_REASONS = _LOW_BLOCK_REASONS | frozenset({"DNS_COUNTRY_MISMATCH"})


@dataclass(frozen=True)
class ProxyGuardReport:
    ok: bool
    scheme: str = "socks5h"
    mode: str = "balanced"
    exit_ip_redacted: str = ""
    exit_country: str = ""
    exit_isp: str = ""
    exit_asn: int | None = None
    dns_action: str = "SKIPPED"  # ALLOW | WARN_ALLOWED | BLOCK | SKIPPED
    block_reasons: list[str] = field(default_factory=list)
    soft_warnings: list[str] = field(default_factory=list)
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
        parts.append("DNS Clean" if self.dns_action == "ALLOW" else "DNS Safe")
        return " · ".join(parts)


class ProxyChecker:
    def __init__(
        self,
        enabled: bool,
        test_url: str,
        timeout: int = 12,
        *,
        mode: str = "balanced",
        dns_probes: int = 2,
    ) -> None:
        self.enabled = enabled
        self.test_url = test_url or "https://api.ipify.org?format=json"
        self.timeout = max(5, int(timeout))
        self.mode = mode if mode in {"balanced", "low", "strict"} else "balanced"
        self.dns_probes = max(1, min(int(dns_probes), 6))

    def _run_sync(
        self,
        proxy: dict[str, Any],
        *,
        mode: str,
        expected_country: str = "",
        checks: int = 1,
    ) -> ProxyGuardReport:
        if not self.enabled:
            return ProxyGuardReport(ok=True, scheme="socks5h", mode=mode, dns_action="SKIPPED")

        policy = mode if mode in {"balanced", "low", "strict"} else "balanced"
        ip_url = self.test_url
        if not ip_url.startswith("https://"):
            ip_url = "https://api.ipify.org?format=json"
        timeout_pair = (float(min(self.timeout, 10)), float(self.timeout))

        last_report: ProxyGuardReport | None = None
        # Try socks5h:// (proxy-side DNS) first; fall back to http:// (HTTP CONNECT proxy-side DNS).
        # Local-DNS socks5:// is NEVER permitted.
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
                    mode=policy,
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

            all_reasons = list(res.get("reasons") or [])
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
            latency_ms = int(res.get("duration_ms") or 0)

            if expected_country and exit_cc and exit_cc != expected_country.upper():
                if "EXIT_COUNTRY_MISMATCH" not in all_reasons:
                    all_reasons.append("EXIT_COUNTRY_MISMATCH")

            has_live_exit = bool((res.get("metrics") or {}).get("unique_exits"))

            if policy == "strict":
                blocking = list(all_reasons)
                soft: list[str] = []
                ok = len(blocking) == 0 and bool(res.get("allowed"))
            else:
                block_set = _BALANCED_BLOCK_REASONS if policy == "balanced" else _LOW_BLOCK_REASONS
                blocking = [r for r in all_reasons if r in block_set]
                if not has_live_exit and not blocking:
                    blocking.append("proxy_error")
                soft = [r for r in all_reasons if r not in block_set]
                ok = has_live_exit and len(blocking) == 0

            if ok and not soft:
                dns_action = "ALLOW"
            elif ok:
                dns_action = "WARN_ALLOWED"
            else:
                dns_action = "BLOCK"

            report = ProxyGuardReport(
                ok=ok,
                scheme=scheme,
                mode=policy,
                exit_ip_redacted=exit_ip,
                exit_country=exit_cc,
                exit_isp=exit_isp,
                exit_asn=exit_asn if isinstance(exit_asn, int) else None,
                dns_action=dns_action,
                block_reasons=blocking,
                soft_warnings=soft,
                troubleshooting=hints,
                latency_ms=latency_ms,
            )
            if ok:
                return report

            last_report = report
            if "proxy_auth_failed" in blocking:
                return report
            if not any(r in {"proxy_error", "connection_error", "timeout", "unsupported_scheme"} for r in blocking):
                return report

        return last_report or ProxyGuardReport(ok=False, mode=policy, dns_action="BLOCK", block_reasons=["proxy_error"])

    async def verify_and_bind(
        self,
        proxy: dict[str, Any],
        *,
        mode: str | None = None,
        expected_country: str = "",
        checks: int = 1,
    ) -> ProxyGuardReport:
        """Verify proxy connectivity + DNS Leak Gate before binding customer credentials."""
        use_mode = mode if mode in {"balanced", "low", "strict"} else self.mode
        report = await asyncio.to_thread(
            self._run_sync,
            proxy,
            mode=use_mode,
            expected_country=expected_country,
            checks=checks,
        )
        if not report.ok:
            logger.warning(
                "ProxyGuard BLOCKED %s:%s (scheme=%s, mode=%s): %s",
                redact_ip(str(proxy.get("host", ""))) if proxy.get("host") else "?",
                proxy.get("port"),
                report.scheme,
                use_mode,
                ",".join(report.block_reasons) or "unknown",
            )
        return report

    async def verify_raw_line(self, line: str, *, mode: str = "balanced") -> ProxyGuardReport:
        """Admin diagnostic helper: parse a raw proxy line/URL and run ProxyGuard verification."""
        try:
            cfg: ProxyConfig = parse_proxy_line(line, default_scheme="socks5h")
        except SafeProxyError as exc:
            return ProxyGuardReport(
                ok=False,
                mode=mode,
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
            mode=mode,
            checks=2,
        )

    async def check(self, proxy: dict[str, Any], *, mode: str | None = None) -> bool:
        report = await self.verify_and_bind(proxy, mode=mode)
        return report.ok
