"""Tool 1: Reusable Proxy Verifier (Static, Sticky, Rotating, and Batch List Filter).

Combines:
- Static proxy verification discipline (direct-before -> spaced proxy checks -> direct-after,
  trust_env=False, allow_redirects=False, zero credential leaks, symptom-based diagnostics)
- Sticky & Rotating session verification
- 100% Strict & Authentic Live DNS Leak Blocker (blocks any proxy with local DNS/EDNS leak
  or DNS hoster/country mismatch)
- Bounded-concurrency Batch Filter returning clean `passed` vs `blocked` lists for bots/trackers/websites
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import platform
import sys
import time
from typing import Any, Callable, Iterable

import requests

from .config import (
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_IP_CHECK_URL,
    DEFAULT_READ_TIMEOUT,
    ProxyConfig,
    SafeProxyError,
    parse_proxy_line,
    redact_ip,
)
from .dns_guard import (
    StrictDnsGuardResult,
    fetch_exit_ip,
    run_strict_dns_guard,
)


SYMPTOM_HINTS: dict[str, str] = {
    "proxy_auth_failed": "HTTP 407: Re-copy username, password, port, and check IP allowlist/plan status. Do NOT rotate to retry invalid credentials.",
    "local_dns_scheme_blocked": "socks5:// leaks DNS locally. Switch protocol to socks5h:// (proxy-side DNS) or http://.",
    "LOCAL_DNS_LEAK": "BLOCKED: Your local ISP/PC DNS leaked outside the proxy. Verify socks5h:// or switch proxy provider/gateway.",
    "LOCAL_EDNS_LEAK": "BLOCKED: EDNS Client Subnet exposed your local network subnet. Do not use this proxy for sensitive workloads.",
    "DNS_COUNTRY_MISMATCH": "BLOCKED: DNS resolver country does not match proxy exit IP country.",
    "DNS_HOSTER_MISMATCH": "BLOCKED: DNS resolver belongs to a different hoster/ASN than the proxy exit IP (100% strict hoster-match policy).",
    "DNS_CHECK_UNVERIFIED": "BLOCKED (fail-closed): Could not verify authentic live DNS resolvers through this proxy.",
    "LOCAL_IP_LEAK": "BLOCKED: Proxied request returned your own direct IP. Check VPNs, system routing, or gateway credentials.",
    "direct_baseline_unstable": "Your direct baseline IP changed between before and after checks (check VPNs or unstable WAN).",
    "exit_not_static": "Exit IP changed during static/sticky verification window. Check if endpoint is rotating or expired.",
    "expected_exit_mismatch": "Observed exit IP did not match EXPECTED_EXIT_IP from your provider dashboard.",
    "exit_did_not_rotate": "Rotating check returned the exact same IP on every request. Verify rotation policy or sticky default (e.g. 30-min default).",
}


def _diagnose_hints(reasons: list[str]) -> list[str]:
    hints: list[str] = []
    for code in reasons:
        if code in SYMPTOM_HINTS:
            hints.append(SYMPTOM_HINTS[code])
    return list(dict.fromkeys(hints))


def verify_proxy(
    proxy: ProxyConfig,
    *,
    mode: str = "static",
    checks: int | None = None,
    interval_seconds: float | None = None,
    dns_probes: int = 3,
    run_dns_guard: bool = True,
    timeout: tuple[float, float] = (DEFAULT_CONNECT_TIMEOUT, DEFAULT_READ_TIMEOUT),
    ip_check_url: str = DEFAULT_IP_CHECK_URL,
    redact_output: bool = False,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
    ip_fetcher: Callable[[dict[str, str] | None, tuple[float, float], str], str] = fetch_exit_ip,
    dns_runner: Callable[..., StrictDnsGuardResult] = run_strict_dns_guard,
) -> dict[str, Any]:
    """Verify a proxy in `static`, `sticky`, or `rotating` mode with 100% Strict DNS Guard."""
    normalized_mode = str(mode or "static").strip().lower()
    if normalized_mode not in {"static", "sticky", "rotating"}:
        raise SafeProxyError("invalid_mode", "Mode must be 'static', 'sticky', or 'rotating'")

    if checks is None:
        checks = 3 if normalized_mode in {"static", "sticky"} else 4
    if checks < 1 or checks > 20:
        raise SafeProxyError("invalid_checks", "checks must be between 1 and 20")

    if interval_seconds is None:
        interval_seconds = 5.0 if normalized_mode == "static" else (10.0 if normalized_mode == "sticky" else 1.0)
    if interval_seconds < 0:
        raise SafeProxyError("invalid_interval", "interval_seconds cannot be negative")

    verified_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    started = clock_fn()
    reasons: list[str] = []
    check_records: list[dict[str, Any]] = []
    exits: list[str] = []
    before_ip: str | None = None
    after_ip: str | None = None
    dns_result: StrictDnsGuardResult | None = None

    try:
        before_ip = ip_fetcher(None, timeout, ip_check_url)

        proxies = proxy.requests_proxies()
        for idx in range(checks):
            if idx > 0 and interval_seconds > 0:
                sleep_fn(interval_seconds)
            step_start = clock_fn()
            exit_ip = ip_fetcher(proxies, timeout, ip_check_url)
            step_ms = round((clock_fn() - step_start) * 1000)
            elapsed = round(clock_fn() - started, 3)
            exits.append(exit_ip)
            check_records.append({
                "check": idx + 1,
                "elapsed_seconds": elapsed,
                "latency_ms": step_ms,
                "exit_ip": redact_ip(exit_ip) if redact_output else exit_ip,
            })

        after_ip = ip_fetcher(None, timeout, ip_check_url)

        baseline_stable = before_ip == after_ip
        differs_from_direct = all(ip != before_ip and ip != after_ip for ip in exits)
        unique_exits = list(dict.fromkeys(exits))
        same_exit = len(unique_exits) == 1
        rotated = len(unique_exits) > 1
        expected_matches: bool | str = (
            all(ip == proxy.expected_exit_ip for ip in exits)
            if proxy.expected_exit_ip
            else "not_checked"
        )

        if not baseline_stable:
            reasons.append("direct_baseline_unstable")
        if not differs_from_direct:
            reasons.append("LOCAL_IP_LEAK")
        if normalized_mode in {"static", "sticky"} and not same_exit:
            reasons.append("exit_not_static")
        if normalized_mode == "rotating" and not rotated:
            reasons.append("exit_did_not_rotate")
        if proxy.expected_exit_ip and expected_matches is False:
            reasons.append("expected_exit_mismatch")

        # 100% Strict + Authentic Live DNS Leak Blocker Gate
        if run_dns_guard:
            dns_result = dns_runner(
                proxy,
                probes=dns_probes,
                timeout=timeout,
                ip_check_url=ip_check_url,
            )
            if not dns_result.allowed:
                reasons.extend(dns_result.block_reasons)

        dedup_reasons = list(dict.fromkeys(reasons))
        passed = len(dedup_reasons) == 0

        return {
            "outcome": "passed" if passed else "blocked",
            "allowed": passed,
            "mode": normalized_mode,
            "verified_at_utc": verified_at,
            "duration_ms": round((clock_fn() - started) * 1000),
            "environment": {
                "os": f"{platform.system()} {platform.release()}",
                "client": f"Python {sys.version.split()[0]}, requests {requests.__version__}",
            },
            "proxy": proxy.safe_summary(),
            "direct_baseline": {
                "before_ip": redact_ip(before_ip) if before_ip else None,
                "after_ip": redact_ip(after_ip) if after_ip else None,
                "stable": baseline_stable,
            },
            "checks": check_records,
            "metrics": {
                "checks_count": checks,
                "unique_exit_count": len(unique_exits),
                "unique_exits": [redact_ip(ip) if redact_output else ip for ip in unique_exits],
                "same_exit": same_exit,
                "rotated": rotated,
                "direct_differs_from_exit": differs_from_direct,
                "expected_exit_matches": expected_matches,
            },
            "dns_guard": dns_result.to_dict(redact=redact_output) if dns_result else {"skipped": True},
            "reasons": dedup_reasons,
            "troubleshooting": _diagnose_hints(dedup_reasons),
        }

    except SafeProxyError as exc:
        reasons.append(exc.code)
        return {
            "outcome": "blocked",
            "allowed": False,
            "mode": normalized_mode,
            "verified_at_utc": verified_at,
            "duration_ms": round((clock_fn() - started) * 1000),
            "proxy": proxy.safe_summary(),
            "checks": check_records,
            "dns_guard": dns_result.to_dict(redact=redact_output) if dns_result else None,
            "reasons": list(dict.fromkeys(reasons)),
            "error": exc.message,
            "troubleshooting": _diagnose_hints(reasons),
        }


def verify_batch(
    proxy_lines: Iterable[str],
    *,
    default_scheme: str = "http",
    mode: str = "static",
    checks: int = 2,
    interval_seconds: float = 2.0,
    dns_probes: int = 2,
    max_workers: int = 4,
    timeout: tuple[float, float] = (DEFAULT_CONNECT_TIMEOUT, DEFAULT_READ_TIMEOUT),
    redact_output: bool = False,
) -> dict[str, Any]:
    """Filter a batch list of proxies into 100% PASS (DNS-safe) vs BLOCKED/FAILED."""
    raw_lines = [line.strip() for line in proxy_lines if line and line.strip() and not line.strip().startswith("#")]
    if not raw_lines:
        raise SafeProxyError("empty_batch", "Provide at least one proxy line")
    if len(raw_lines) > 100:
        raise SafeProxyError("batch_too_large", "Maximum 100 proxies per batch run to prevent abuse")

    workers = max(1, min(int(max_workers), 8))
    results: list[dict[str, Any]] = []

    def _run_one(index: int, line: str) -> dict[str, Any]:
        try:
            cfg = parse_proxy_line(line, default_scheme=default_scheme)
        except SafeProxyError as exc:
            return {
                "index": index,
                "outcome": "blocked",
                "allowed": False,
                "reasons": [exc.code],
                "error": exc.message,
                "troubleshooting": _diagnose_hints([exc.code]),
            }
        res = verify_proxy(
            cfg,
            mode=mode,
            checks=checks,
            interval_seconds=interval_seconds,
            dns_probes=dns_probes,
            timeout=timeout,
            redact_output=redact_output,
        )
        res["index"] = index
        return res

    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = {pool.submit(_run_one, i + 1, line): i + 1 for i, line in enumerate(raw_lines)}
        for fut in as_completed(future_map):
            results.append(fut.result())

    results.sort(key=lambda item: item["index"])
    passed = [r for r in results if r.get("allowed") is True]
    blocked = [r for r in results if r.get("allowed") is not True]

    return {
        "checked_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "mode": mode,
        "total": len(results),
        "passed_count": len(passed),
        "blocked_count": len(blocked),
        "passed": passed,
        "blocked": blocked,
    }
