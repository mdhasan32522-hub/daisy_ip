"""Reusable GuardedProxyClient for Bots, Tracking Tools, and Website Backends.

Every request automatically enforces:
1. Protocol guard: socks5h:// or HTTP/HTTPS only (zero local DNS resolution).
2. Pre-flight 100% Strict + Authentic Live DNS Leak Gate (cached per TTL or run fresh):
   If the proxy fails DNS leak/hoster verification, ALL requests are BLOCKED (fail-closed).
3. Target URL guard: HTTPS only, optional ALLOWED_HOSTS allowlist, SSRF/private/metadata block.
4. Full RFC 9110 Retry-After engine:
   - Stops immediately on 407 (proxy auth failure) or deterministic 4xx.
   - Honors Retry-After (seconds or all 3 HTTP-date formats) on 429, 500, 502, 503, 504, and 3xx.
   - Defers cleanly (`outcome="deferred"`, UTC `retry_at`, exit code 2) when wait exceeds budget
     or max attempts are exhausted.
5. Never retries non-idempotent writes (POST/PATCH/DELETE) blindly without an explicit opt-in
   or idempotency key.
"""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any, Callable, Iterable, Mapping

import requests

from .config import (
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_READ_TIMEOUT,
    ProxyConfig,
    SafeProxyError,
    validate_target_url,
)
from .dns_guard import StrictDnsGuardResult, run_strict_dns_guard
from .retry_after import (
    REDIRECT_STATUSES,
    RetryAfterOutOfRange,
    RetryBudget,
    RetryDeferred,
    TRANSIENT_STATUSES,
    retry_delay_ms,
    wait_before_retry,
)


IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@dataclass
class GuardedResponse:
    outcome: str  # "success", "deferred", "blocked", "failed"
    exit_code: int  # 0 = success, 1 = failed/blocked, 2 = deferred
    status_code: int = 0
    retries: int = 0
    duration_ms: int = 0
    headers: dict[str, str] | None = None
    body_text: str = ""
    retry_at: str | None = None
    reason: str | None = None
    dns_guard: dict[str, Any] | None = None

    def to_dict(self, *, include_body_preview: int = 1000) -> dict[str, Any]:
        out: dict[str, Any] = {
            "outcome": self.outcome,
            "exit_code": self.exit_code,
            "status_code": self.status_code,
            "retries": self.retries,
            "duration_ms": self.duration_ms,
        }
        if self.retry_at:
            out["retry_at"] = self.retry_at
        if self.reason:
            out["reason"] = self.reason
        if self.dns_guard:
            out["dns_guard"] = self.dns_guard
        if self.body_text:
            out["body_preview"] = self.body_text[:include_body_preview]
            out["body_length"] = len(self.body_text)
        return out


class GuardedProxyClient:
    """Drop-in HTTP client guarded by 100% Strict DNS Leak Blocker + RFC 9110 Retry-After."""

    def __init__(
        self,
        proxy: ProxyConfig,
        *,
        allowed_hosts: Iterable[str] | None = None,
        max_attempts: int = 2,
        max_wait_ms: int = 10_000,
        timeout: tuple[float, float] = (DEFAULT_CONNECT_TIMEOUT, DEFAULT_READ_TIMEOUT),
        dns_gate_ttl_seconds: float = 300.0,
        dns_probes: int = 3,
        allow_loopback_http: bool = False,
        dns_runner: Callable[..., StrictDnsGuardResult] = run_strict_dns_guard,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
        now_ms_fn: Callable[[], int] = lambda: int(time.time() * 1000),
    ) -> None:
        self.proxy = proxy
        self.allowed_hosts = set(allowed_hosts) if allowed_hosts is not None else None
        self.max_attempts = max(1, int(max_attempts))
        self.max_wait_ms = max(0, int(max_wait_ms))
        self.timeout = timeout
        self.dns_gate_ttl_seconds = max(0.0, float(dns_gate_ttl_seconds))
        self.dns_probes = max(1, int(dns_probes))
        self.allow_loopback_http = allow_loopback_http
        self._dns_runner = dns_runner
        self._sleep = sleep_fn
        self._clock = clock_fn
        self._now_ms = now_ms_fn

        self._last_dns_result: StrictDnsGuardResult | None = None
        self._last_dns_checked_at: float = 0.0

    def ensure_dns_gate(self, *, force: bool = False) -> StrictDnsGuardResult:
        """Run (or reuse within TTL) the 100% Strict DNS Leak Blocker. Raises SafeProxyError if BLOCKED."""
        now = self._clock()
        if (
            not force
            and self._last_dns_result is not None
            and self._last_dns_result.allowed
            and (now - self._last_dns_checked_at) < self.dns_gate_ttl_seconds
        ):
            return self._last_dns_result

        result = self._dns_runner(self.proxy, probes=self.dns_probes, timeout=self.timeout)
        self._last_dns_result = result
        self._last_dns_checked_at = now
        if not result.allowed:
            raise SafeProxyError(
                "dns_leak_blocked",
                "Blocked by 100% Strict DNS Leak Guard: " + ", ".join(result.block_reasons),
                details=result.to_dict(redact=True),
            )
        return result

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        data: Any = None,
        allow_retry_non_idempotent: bool = False,
        force_dns_recheck: bool = False,
    ) -> GuardedResponse:
        """Execute a guarded request with pre-flight strict DNS block + RFC 9110 Retry-After."""
        started = self._clock()
        verb = str(method or "GET").strip().upper()
        budget = RetryBudget(remaining_ms=self.max_wait_ms)
        retries = 0
        last_status = 0

        try:
            validated_url = validate_target_url(
                url,
                allowed_hosts=self.allowed_hosts,
                allow_loopback_http=self.allow_loopback_http,
            )
            dns_res = self.ensure_dns_gate(force=force_dns_recheck)
        except SafeProxyError as exc:
            return GuardedResponse(
                outcome="blocked",
                exit_code=1,
                duration_ms=round((self._clock() - started) * 1000),
                reason=exc.code,
                dns_guard=exc.details or (self._last_dns_result.to_dict(redact=True) if self._last_dns_result else None),
            )

        can_retry = verb in IDEMPOTENT_METHODS or allow_retry_non_idempotent or bool(
            headers and any(k.lower() == "idempotency-key" for k in headers)
        )
        attempts_limit = self.max_attempts if can_retry else 1
        proxies = self.proxy.requests_proxies()

        try:
            for attempt in range(attempts_limit):
                try:
                    with requests.Session() as session:
                        session.trust_env = False
                        resp = session.request(
                            verb,
                            validated_url,
                            headers=dict(headers) if headers else None,
                            params=params,
                            json=json_body,
                            data=data,
                            proxies=proxies,
                            timeout=self.timeout,
                            allow_redirects=False,
                        )
                except requests.exceptions.Timeout:
                    if attempt == attempts_limit - 1:
                        return GuardedResponse(
                            outcome="failed",
                            exit_code=1,
                            status_code=last_status,
                            retries=retries,
                            duration_ms=round((self._clock() - started) * 1000),
                            reason="timeout_attempts_exhausted",
                            dns_guard=dns_res.to_dict(redact=True),
                        )
                    wait_before_retry(
                        (2 ** attempt) * 1000,
                        budget,
                        sleep_fn=self._sleep,
                        now_ms=self._now_ms(),
                    )
                    retries += 1
                    continue
                except requests.exceptions.ProxyError:
                    return GuardedResponse(
                        outcome="failed",
                        exit_code=1,
                        retries=retries,
                        duration_ms=round((self._clock() - started) * 1000),
                        reason="proxy_error",
                        dns_guard=dns_res.to_dict(redact=True),
                    )
                except requests.exceptions.SSLError:
                    return GuardedResponse(
                        outcome="failed",
                        exit_code=1,
                        retries=retries,
                        duration_ms=round((self._clock() - started) * 1000),
                        reason="tls_error",
                        dns_guard=dns_res.to_dict(redact=True),
                    )
                except requests.exceptions.RequestException:
                    return GuardedResponse(
                        outcome="failed",
                        exit_code=1,
                        retries=retries,
                        duration_ms=round((self._clock() - started) * 1000),
                        reason="connection_error",
                        dns_guard=dns_res.to_dict(redact=True),
                    )

                last_status = resp.status_code

                # 407: NEVER rotate/retry invalid proxy credentials
                if last_status == 407:
                    return GuardedResponse(
                        outcome="failed",
                        exit_code=1,
                        status_code=407,
                        retries=retries,
                        duration_ms=round((self._clock() - started) * 1000),
                        reason="proxy_authentication_failed",
                        dns_guard=dns_res.to_dict(redact=True),
                    )

                retry_after_hdr = resp.headers.get("Retry-After")

                # RFC 9110 §10.2.3: 3xx with Retry-After or transient 429/500/502/503/504
                is_transient = last_status in TRANSIENT_STATUSES or (
                    last_status in REDIRECT_STATUSES and bool(retry_after_hdr)
                )
                if is_transient:
                    delay_ms = retry_delay_ms(
                        retry_after_hdr,
                        fallback_ms=(2 ** attempt) * 1000,
                        now_ms=self._now_ms(),
                    )
                    if attempt == attempts_limit - 1:
                        raise RetryDeferred(delay_ms, "maximum_attempts_reached", now_ms=self._now_ms())
                    wait_before_retry(delay_ms, budget, sleep_fn=self._sleep, now_ms=self._now_ms())
                    retries += 1
                    continue

                if 200 <= last_status < 400:
                    safe_headers = {
                        k: v
                        for k, v in resp.headers.items()
                        if k.lower() not in {"set-cookie", "authorization", "proxy-authorization"}
                    }
                    return GuardedResponse(
                        outcome="success",
                        exit_code=0,
                        status_code=last_status,
                        retries=retries,
                        duration_ms=round((self._clock() - started) * 1000),
                        headers=safe_headers,
                        body_text=resp.text,
                        dns_guard=dns_res.to_dict(redact=True),
                    )

                # Deterministic 4xx (except 407/429 handled above): stop without retrying
                return GuardedResponse(
                    outcome="failed",
                    exit_code=1,
                    status_code=last_status,
                    retries=retries,
                    duration_ms=round((self._clock() - started) * 1000),
                    reason=f"http_status_{last_status}",
                    dns_guard=dns_res.to_dict(redact=True),
                )

        except RetryDeferred as deferred:
            return GuardedResponse(
                outcome="deferred",
                exit_code=2,
                status_code=last_status,
                retries=retries,
                duration_ms=round((self._clock() - started) * 1000),
                retry_at=deferred.retry_at,
                reason=deferred.reason,
                dns_guard=dns_res.to_dict(redact=True),
            )
        except RetryAfterOutOfRange:
            return GuardedResponse(
                outcome="failed",
                exit_code=1,
                status_code=last_status,
                retries=retries,
                duration_ms=round((self._clock() - started) * 1000),
                reason="retry_after_out_of_range",
                dns_guard=dns_res.to_dict(redact=True),
            )

        return GuardedResponse(
            outcome="failed",
            exit_code=1,
            status_code=last_status,
            retries=retries,
            duration_ms=round((self._clock() - started) * 1000),
            reason="maximum_attempts_reached",
            dns_guard=dns_res.to_dict(redact=True),
        )

    def get(self, url: str, **kwargs: Any) -> GuardedResponse:
        return self.request("GET", url, **kwargs)
