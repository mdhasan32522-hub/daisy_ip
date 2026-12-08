"""Proxy Guard Toolkit — Reusable Proxy Verifier, 100% Strict DNS Leak Blocker, & RFC 9110 Retry-After Client."""

from .client import GuardedProxyClient, GuardedResponse
from .config import (
    ProxyConfig,
    SafeProxyError,
    parse_proxy_config,
    parse_proxy_line,
    redact_ip,
    validate_target_url,
)
from .dns_guard import (
    DnsProbeObservation,
    IpMetadata,
    StrictDnsGuardResult,
    evaluate_strict_dns_policy,
    run_strict_dns_guard,
)
from .retry_after import (
    RetryAfterOutOfRange,
    RetryBudget,
    RetryDeferred,
    retry_delay_ms,
    wait_before_retry,
)
from .verifier import verify_batch, verify_proxy

__all__ = [
    "DnsProbeObservation",
    "GuardedProxyClient",
    "GuardedResponse",
    "IpMetadata",
    "ProxyConfig",
    "RetryAfterOutOfRange",
    "RetryBudget",
    "RetryDeferred",
    "SafeProxyError",
    "StrictDnsGuardResult",
    "evaluate_strict_dns_policy",
    "parse_proxy_config",
    "parse_proxy_line",
    "redact_ip",
    "retry_delay_ms",
    "run_strict_dns_guard",
    "validate_target_url",
    "verify_batch",
    "verify_proxy",
    "wait_before_retry",
]
