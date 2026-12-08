"""Strict, fail-closed proxy configuration, URL validation, SSRF guard, and redaction.

Security invariants:
- NEVER allow local-DNS SOCKS5 (`socks5://`). Only `socks5h://`, `http`, or `https`
  proxy schemes are accepted so target hostnames are always resolved on the proxy side.
- NEVER embed passwords or full credential proxy URLs into exception messages or logs.
- Strictly validate hostnames, ports, IPv6 brackets, HTTPS targets, allowlists,
  and block private/loopback/link-local/metadata addresses (SSRF protection).
"""

from __future__ import annotations

from dataclasses import dataclass
from ipaddress import ip_address
import math
import re
from typing import Any, Iterable, Mapping
from urllib.parse import quote, urlsplit


ALLOWED_PROXY_SCHEMES = frozenset({"http", "https", "socks5h"})
FORBIDDEN_LOCAL_DNS_SCHEMES = frozenset({"socks5", "socks4"})

DEFAULT_IP_CHECK_URL = "https://api.ipify.org?format=json"
DEFAULT_CONNECT_TIMEOUT = 10.0
DEFAULT_READ_TIMEOUT = 20.0
DEFAULT_VERIFY_INTERVAL = 30.0


class SafeProxyError(RuntimeError):
    """Error safe to print or return in JSON APIs (guaranteed free of proxy credentials)."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True)
class ProxyConfig:
    """Validated proxy endpoint configuration."""

    scheme: str
    host: str
    port: int
    username: str
    password: str
    expected_exit_ip: str = ""
    label: str = ""

    def proxy_url(self) -> str:
        """Build percent-encoded proxy URL for internal HTTP client use ONLY.

        NEVER log, print, or serialize the return value of this method.
        """
        user = quote(self.username, safe="")
        pwd = quote(self.password, safe="")
        host_fmt = f"[{self.host}]" if ":" in self.host else self.host
        return f"{self.scheme}://{user}:{pwd}@{host_fmt}:{self.port}"

    def requests_proxies(self) -> dict[str, str]:
        url = self.proxy_url()
        return {"http": url, "https": url}

    def safe_summary(self) -> dict[str, Any]:
        """Credential-free summary safe for logs and API responses."""
        return {
            "scheme": self.scheme,
            "host": redact_host(self.host),
            "port": self.port,
            "has_auth": bool(self.username or self.password),
            "expected_exit_ip": self.expected_exit_ip or None,
            "label": self.label or None,
        }


def positive_seconds(value: Any, name: str, default: float) -> float:
    raw = default if value is None or str(value).strip() == "" else value
    try:
        parsed = float(raw)
    except (TypeError, ValueError):
        raise SafeProxyError("invalid_config", f"{name} must be a positive number") from None
    if not math.isfinite(parsed) or parsed <= 0:
        raise SafeProxyError("invalid_config", f"{name} must be finite and greater than zero")
    return parsed


def redact_ip(value: str) -> str:
    """Redact an IPv4 or IPv6 address for safe shareable diagnostics."""
    cleaned = str(value or "").strip()
    try:
        addr = ip_address(cleaned)
    except ValueError:
        return "invalid_ip"
    if addr.version == 4:
        parts = str(addr).split(".")
        return f"{parts[0]}.{parts[1]}.{parts[2]}.xxx"
    groups = addr.exploded.split(":")
    return ":".join(groups[:4]) + "::"


def redact_host(host: str) -> str:
    """Redact raw IP hosts; keep domain hostnames readable."""
    cleaned = str(host or "").strip().strip("[]")
    try:
        ip_address(cleaned)
        return redact_ip(cleaned)
    except ValueError:
        return cleaned


def validate_scheme(scheme: str, *, auto_upgrade_socks5: bool = False) -> str:
    """Validate proxy protocol and hard-block local-DNS SOCKS schemes."""
    normalized = str(scheme or "http").strip().lower().rstrip(":/")
    if normalized in FORBIDDEN_LOCAL_DNS_SCHEMES:
        if auto_upgrade_socks5 and normalized == "socks5":
            return "socks5h"
        raise SafeProxyError(
            "local_dns_scheme_blocked",
            f"Proxy scheme '{normalized}://' resolves DNS locally and causes DNS leaks. "
            "Use 'socks5h://' (proxy-side DNS) or 'http://' instead.",
        )
    if normalized not in ALLOWED_PROXY_SCHEMES:
        raise SafeProxyError(
            "unsupported_scheme",
            "PROXY_SCHEME must be http, https, or socks5h",
        )
    return normalized


def validate_host(host: str) -> str:
    cleaned = str(host or "").strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if not cleaned or any(ch.isspace() or ch in "/?#@" for ch in cleaned):
        raise SafeProxyError(
            "invalid_host",
            "PROXY_HOST must be a bare hostname or IP address without a URL scheme, path, credentials, or port",
        )
    if ":" in cleaned:
        try:
            addr = ip_address(cleaned)
            if addr.version != 6:
                raise ValueError
            cleaned = str(addr)
        except ValueError:
            raise SafeProxyError(
                "invalid_host",
                "Use a valid IPv6 host; keep the port separate in PROXY_PORT",
            ) from None
    return cleaned


def validate_port(port: Any) -> int:
    try:
        parsed = int(str(port).strip())
    except (TypeError, ValueError):
        raise SafeProxyError("invalid_port", "PROXY_PORT must be an integer") from None
    if not 1 <= parsed <= 65535:
        raise SafeProxyError("invalid_port", "PROXY_PORT must be between 1 and 65535")
    return parsed


def validate_expected_ip(value: str | None) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        return ""
    try:
        return str(ip_address(cleaned))
    except ValueError:
        raise SafeProxyError("invalid_expected_ip", "EXPECTED_EXIT_IP must be a valid IP address") from None


def parse_proxy_config(
    data: Mapping[str, Any],
    *,
    auto_upgrade_socks5: bool = False,
) -> ProxyConfig:
    """Build a strict ProxyConfig from a dict or environment mapping."""
    scheme = validate_scheme(
        data.get("scheme") or data.get("PROXY_SCHEME") or "http",
        auto_upgrade_socks5=auto_upgrade_socks5,
    )
    raw_host = data.get("host") if "host" in data else data.get("PROXY_HOST")
    raw_port = data.get("port") if "port" in data else data.get("PROXY_PORT")
    raw_user = data.get("username") if "username" in data else data.get("PROXY_USER") or data.get("PROXY_USERNAME")
    raw_pass = data.get("password") if "password" in data else data.get("PROXY_PASSWORD")
    raw_expected = data.get("expected_exit_ip") if "expected_exit_ip" in data else data.get("EXPECTED_EXIT_IP")
    label = str(data.get("label") or "").strip()

    missing = []
    if not raw_host:
        missing.append("PROXY_HOST")
    if raw_port is None or str(raw_port).strip() == "":
        missing.append("PROXY_PORT")
    if not raw_user:
        missing.append("PROXY_USER")
    if not raw_pass:
        missing.append("PROXY_PASSWORD")
    if missing:
        raise SafeProxyError("missing_fields", "Missing required proxy fields: " + ", ".join(missing))

    return ProxyConfig(
        scheme=scheme,
        host=validate_host(str(raw_host)),
        port=validate_port(raw_port),
        username=str(raw_user),
        password=str(raw_pass),
        expected_exit_ip=validate_expected_ip(str(raw_expected or "")),
        label=label,
    )


def parse_proxy_line(
    line: str,
    *,
    default_scheme: str = "http",
    auto_upgrade_socks5: bool = False,
) -> ProxyConfig:
    """Parse a single proxy line in either URL or HOST:PORT:USER:PASS format.

    Supports:
    - `http://user:pass@host:port` or `socks5h://user:pass@host:port`
    - `host:port:user:pass` (preserves colons inside password by splitting max 3 times)
    - `[ipv6]:port:user:pass`
    """
    text = str(line or "").strip()
    if not text or text.startswith("#"):
        raise SafeProxyError("empty_proxy_line", "Proxy line is empty or a comment")

    if "://" in text:
        parsed = urlsplit(text)
        scheme = validate_scheme(parsed.scheme, auto_upgrade_socks5=auto_upgrade_socks5)
        if not parsed.hostname or parsed.port is None:
            raise SafeProxyError("invalid_proxy_line", "Proxy URL must include host and port")
        if not parsed.username or not parsed.password:
            raise SafeProxyError("missing_fields", "Proxy URL must include username and password")
        return ProxyConfig(
            scheme=scheme,
            host=validate_host(parsed.hostname),
            port=validate_port(parsed.port),
            username=parsed.username,
            password=parsed.password,
        )

    # IPv6 bracketed form: [2001:db8::1]:8080:user:pass
    m_v6 = re.match(r"^\[([^\]]+)\]:([^:]+):([^:]+):(.*)$", text)
    if m_v6:
        host, port, user, pwd = m_v6.groups()
        return parse_proxy_config(
            {
                "scheme": default_scheme,
                "host": host,
                "port": port,
                "username": user,
                "password": pwd,
            },
            auto_upgrade_socks5=auto_upgrade_socks5,
        )

    parts = text.split(":", 3)
    if len(parts) != 4:
        raise SafeProxyError(
            "invalid_proxy_line",
            "Expected HOST:PORT:USER:PASSWORD or scheme://USER:PASSWORD@HOST:PORT",
        )
    host, port, user, pwd = parts
    return parse_proxy_config(
        {
            "scheme": default_scheme,
            "host": host,
            "port": port,
            "username": user,
            "password": pwd,
        },
        auto_upgrade_socks5=auto_upgrade_socks5,
    )


def is_private_or_metadata_host(hostname: str) -> bool:
    """Block loopback, private RFC1918, link-local, cloud metadata (169.254.169.254), etc."""
    h = hostname.strip().lower().strip("[]")
    if h in {"localhost", "metadata.google.internal", "metadata"} or h.endswith(".local") or h.endswith(".internal"):
        return True
    try:
        addr = ip_address(h)
        return (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_multicast
            or addr.is_reserved
            or addr.is_unspecified
        )
    except ValueError:
        return False


def validate_target_url(
    url: str,
    *,
    allowed_hosts: Iterable[str] | None = None,
    allow_loopback_http: bool = False,
) -> str:
    """Validate destination URL against HTTPS-only, allowlist, and SSRF rules."""
    cleaned = str(url or "").strip()
    parsed = urlsplit(cleaned)
    if not parsed.hostname:
        raise SafeProxyError("invalid_target_url", "Target URL must include a valid hostname")
    if parsed.username or parsed.password or parsed.fragment:
        raise SafeProxyError("invalid_target_url", "Target URL must not contain embedded credentials or a fragment")

    hostname = parsed.hostname.lower()
    is_loopback = hostname in {"localhost", "127.0.0.1", "::1"}

    if parsed.scheme != "https":
        if not (allow_loopback_http and parsed.scheme == "http" and is_loopback):
            raise SafeProxyError("https_required", "Target URL must use HTTPS")

    if not allow_loopback_http and is_private_or_metadata_host(hostname):
        raise SafeProxyError("ssrf_blocked", "Private, loopback, and cloud metadata destinations are blocked")

    if parsed.port is not None and not (allow_loopback_http and is_loopback):
        if parsed.port != 443:
            raise SafeProxyError("non_default_port_blocked", "Only default HTTPS port 443 is permitted")

    if allowed_hosts is not None:
        normalized_allow = {h.strip().lower() for h in allowed_hosts if h and h.strip()}
        if normalized_allow and hostname not in normalized_allow:
            raise SafeProxyError("target_not_allowlisted", f"Host '{hostname}' is not in ALLOWED_HOSTS")

    return cleaned
