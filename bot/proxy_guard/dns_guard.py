"""100% Strict & Authentic Live DNS Leak Blocker for Proxy Workflows.

Design guarantees:
1. Protocol enforcement: Only proxy-side DNS schemes (`socks5h://`, `http://`, `https://`)
   are allowed; local-DNS `socks5://` is hard-blocked before any socket opens.
2. Live uncached probes: Uses unique 32-hex random subdomains (`<32hex>.edns.ip-api.com/json`)
   so DNS responses cannot be served from local cache, capturing BOTH recursive DNS
   resolver (`dns`) AND EDNS Client Subnet (`edns`) leakage.
3. Authentic IP/ASN/Hoster metadata: Enriches the proxy exit IP and every observed DNS/EDNS
   resolver with live ASN, ISP, organization, and country metadata (`ipwho.is` + `ipinfo.io`
   fallback).
4. 100% Strict Fail-Closed Verdict:
   - BLOCK if any DNS probe fails or metadata cannot be verified (`DNS_CHECK_UNVERIFIED`).
   - BLOCK if proxy exit IP equals local direct IP (`LOCAL_IP_LEAK`).
   - BLOCK if any proxied DNS or EDNS IP/ASN leaks your local baseline (`LOCAL_DNS_LEAK`).
   - BLOCK if any proxied DNS/EDNS resolver country differs from proxy exit country (`DNS_COUNTRY_MISMATCH`).
   - BLOCK if any proxied DNS resolver does not match the proxy exit IP's authentic hoster/ISP/ASN
     (`DNS_HOSTER_MISMATCH`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from ipaddress import ip_address, ip_network
import re
import secrets
from typing import Any, Callable

import requests

from .config import (
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_IP_CHECK_URL,
    DEFAULT_READ_TIMEOUT,
    ProxyConfig,
    SafeProxyError,
    redact_ip,
)


EDNS_PROBE_TEMPLATE = "https://{token}.edns.ip-api.com/json"
IPWHOIS_TEMPLATE = "https://ipwho.is/{ip}"
IPINFO_TEMPLATE = "https://ipinfo.io/{ip}/json"

# Common corporate legal suffixes stripped during authentic hoster/ISP name comparison
ORG_STOPWORDS = frozenset({
    "inc", "llc", "ltd", "limited", "corp", "corporation", "co", "company",
    "gmbh", "bv", "nv", "sa", "ag", "plc", "pte", "srl", "spa", "ab",
    "communications", "communication", "telecom", "telecommunications",
    "networks", "network", "internet", "services", "service", "solutions",
    "technologies", "technology", "group", "holdings", "holding", "systems",
    "data", "hosting", "cloud", "isp", "the", "of", "and",
})


@dataclass
class IpMetadata:
    ip: str
    country_code: str = ""
    country: str = ""
    asn: int | None = None
    isp: str = ""
    org: str = ""
    source: str = ""

    def to_dict(self, *, redact: bool = False) -> dict[str, Any]:
        return {
            "ip": redact_ip(self.ip) if redact else self.ip,
            "country_code": self.country_code,
            "country": self.country,
            "asn": self.asn,
            "isp": self.isp,
            "org": self.org,
            "source": self.source,
        }


@dataclass
class DnsProbeObservation:
    dns_ip: str
    dns_geo: str
    dns_meta: IpMetadata | None = None
    edns_ip: str = ""
    edns_geo: str = ""
    edns_meta: IpMetadata | None = None

    def to_dict(self, *, redact: bool = False) -> dict[str, Any]:
        return {
            "dns_ip": redact_ip(self.dns_ip) if redact else self.dns_ip,
            "dns_geo": self.dns_geo,
            "dns_meta": self.dns_meta.to_dict(redact=redact) if self.dns_meta else None,
            "edns_ip": (redact_ip(self.edns_ip) if redact else self.edns_ip) if self.edns_ip else None,
            "edns_geo": self.edns_geo or None,
            "edns_meta": self.edns_meta.to_dict(redact=redact) if self.edns_meta else None,
        }


@dataclass
class StrictDnsGuardResult:
    allowed: bool
    action: str  # "ALLOW" or "BLOCK"
    checked_at_utc: str
    block_reasons: list[str] = field(default_factory=list)
    exit_profile: IpMetadata | None = None
    local_baseline_exit: IpMetadata | None = None
    proxied_dns_observations: list[DnsProbeObservation] = field(default_factory=list)
    local_dns_ips_redacted: list[str] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)

    def to_dict(self, *, redact: bool = False) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "action": self.action,
            "checked_at_utc": self.checked_at_utc,
            "block_reasons": list(self.block_reasons),
            "exit_profile": self.exit_profile.to_dict(redact=redact) if self.exit_profile else None,
            "local_baseline_exit": (
                self.local_baseline_exit.to_dict(redact=True) if self.local_baseline_exit else None
            ),
            "proxied_dns_observations": [o.to_dict(redact=redact) for o in self.proxied_dns_observations],
            "local_dns_ips_redacted": list(self.local_dns_ips_redacted),
            "diagnostics": list(self.diagnostics),
        }


def _normalize_org_tokens(text: str) -> set[str]:
    """Extract normalized meaningful tokens from an ISP/Org/Geo string for hoster matching."""
    if not text:
        return set()
    # If geo format is "Country - Hoster Name", take the hoster half
    cleaned = text.split(" - ", 1)[1] if " - " in text else text
    # Remove leading ASN prefix like "AS15169 "
    cleaned = re.sub(r"\bAS\d+\b", " ", cleaned, flags=re.IGNORECASE)
    tokens = re.findall(r"[a-z0-9]{2,}", cleaned.lower())
    return {t for t in tokens if t not in ORG_STOPWORDS}


def same_ipv4_slash24(ip_a: str, ip_b: str) -> bool:
    try:
        a = ip_address(ip_a)
        b = ip_address(ip_b)
    except ValueError:
        return False
    if a.version != b.version:
        return False
    if a.version == 4:
        return ip_network(f"{a}/24", strict=False) == ip_network(f"{b}/24", strict=False)
    return ip_network(f"{a}/48", strict=False) == ip_network(f"{b}/48", strict=False)


def hoster_matches(exit_meta: IpMetadata, resolver_meta: IpMetadata | None, resolver_geo: str = "") -> bool:
    """100% strict check: does the DNS resolver belong to the proxy exit IP's authentic hoster/ISP?"""
    if resolver_meta is None:
        return False

    # 1. Exact ASN match (strongest authentic proof of same hoster/ISP)
    if exit_meta.asn is not None and resolver_meta.asn is not None:
        if exit_meta.asn == resolver_meta.asn:
            return True

    # 2. Same /24 (IPv4) or /48 (IPv6) block as exit IP
    if same_ipv4_slash24(exit_meta.ip, resolver_meta.ip):
        return True

    # 3. Same authentic ISP / Organization entity (handles multi-ASN ISPs/hosters)
    exit_tokens = _normalize_org_tokens(exit_meta.org) | _normalize_org_tokens(exit_meta.isp)
    res_tokens = (
        _normalize_org_tokens(resolver_meta.org)
        | _normalize_org_tokens(resolver_meta.isp)
        | _normalize_org_tokens(resolver_geo)
    )
    if exit_tokens and res_tokens:
        overlap = exit_tokens & res_tokens
        if overlap:
            return True

    return False


def _http_get_json(
    url: str,
    proxies: dict[str, str] | None,
    timeout: tuple[float, float],
) -> dict[str, Any]:
    """Perform an isolated HTTPS GET (trust_env=False, allow_redirects=False) returning JSON."""
    try:
        with requests.Session() as session:
            session.trust_env = False
            resp = session.get(url, proxies=proxies, timeout=timeout, allow_redirects=False)
            if resp.status_code == 407:
                raise SafeProxyError("proxy_auth_failed", "HTTP 407: proxy authentication failed")
            if resp.status_code != 200:
                raise SafeProxyError("unexpected_status", f"Endpoint returned HTTP {resp.status_code}")
            data = resp.json()
            if not isinstance(data, dict):
                raise SafeProxyError("invalid_json", "Expected JSON object from endpoint")
            return data
    except SafeProxyError:
        raise
    except requests.exceptions.ProxyError:
        raise SafeProxyError(
            "proxy_error",
            "Proxy connection failed: check scheme (http/socks5h), host, port, credentials, and allowlist",
        ) from None
    except requests.exceptions.SSLError:
        raise SafeProxyError("tls_error", "TLS certificate verification failed; do not disable TLS verification") from None
    except requests.exceptions.Timeout:
        raise SafeProxyError("timeout", "Request timed out while contacting endpoint") from None
    except requests.exceptions.InvalidSchema:
        raise SafeProxyError("unsupported_scheme", "Install requests[socks] and use http, https, or socks5h") from None
    except requests.exceptions.RequestException:
        raise SafeProxyError("connection_error", "Network connection error while contacting endpoint") from None
    except ValueError:
        raise SafeProxyError("invalid_json", "Endpoint returned non-JSON body") from None


def fetch_exit_ip(
    proxies: dict[str, str] | None,
    timeout: tuple[float, float] = (DEFAULT_CONNECT_TIMEOUT, DEFAULT_READ_TIMEOUT),
    ip_check_url: str = DEFAULT_IP_CHECK_URL,
) -> str:
    payload = _http_get_json(ip_check_url, proxies=proxies, timeout=timeout)
    raw = payload.get("ip")
    if not isinstance(raw, str):
        raise SafeProxyError("invalid_response", "IP lookup JSON did not contain a string 'ip' field")
    try:
        return str(ip_address(raw.strip()))
    except ValueError:
        raise SafeProxyError("invalid_response", "IP lookup returned an invalid IP string") from None


def fetch_ip_metadata(
    target_ip: str,
    proxies: dict[str, str] | None = None,
    timeout: tuple[float, float] = (DEFAULT_CONNECT_TIMEOUT, DEFAULT_READ_TIMEOUT),
) -> IpMetadata:
    """Fetch authentic ASN, ISP, organization, and country metadata for an IP address."""
    cleaned_ip = str(ip_address(target_ip.strip()))

    # Primary: ipwho.is
    try:
        data = _http_get_json(IPWHOIS_TEMPLATE.format(ip=cleaned_ip), proxies=proxies, timeout=timeout)
        if data.get("success") is True:
            conn = data.get("connection") if isinstance(data.get("connection"), dict) else {}
            asn_val = conn.get("asn")
            asn_int = int(asn_val) if isinstance(asn_val, int) or (isinstance(asn_val, str) and asn_val.isdigit()) else None
            return IpMetadata(
                ip=cleaned_ip,
                country_code=str(data.get("country_code") or "").upper(),
                country=str(data.get("country") or ""),
                asn=asn_int,
                isp=str(conn.get("isp") or ""),
                org=str(conn.get("org") or ""),
                source="ipwho.is",
            )
    except SafeProxyError:
        pass

    # Fallback: ipinfo.io
    try:
        data = _http_get_json(IPINFO_TEMPLATE.format(ip=cleaned_ip), proxies=proxies, timeout=timeout)
        org_raw = str(data.get("org") or "")
        asn_int = None
        org_name = org_raw
        m = re.match(r"^AS(\d+)\s+(.*)$", org_raw)
        if m:
            asn_int = int(m.group(1))
            org_name = m.group(2).strip()
        cc = str(data.get("country") or "").upper()
        if cc or asn_int is not None or org_name:
            return IpMetadata(
                ip=cleaned_ip,
                country_code=cc,
                country=cc,
                asn=asn_int,
                isp=org_name,
                org=org_name,
                source="ipinfo.io",
            )
    except SafeProxyError:
        pass

    raise SafeProxyError("metadata_unavailable", f"Could not verify authentic ASN/hoster metadata for {redact_ip(cleaned_ip)}")


def probe_live_dns(
    proxies: dict[str, str] | None,
    timeout: tuple[float, float] = (DEFAULT_CONNECT_TIMEOUT, DEFAULT_READ_TIMEOUT),
    probes: int = 3,
    meta_lookup: Callable[[str], IpMetadata] | None = None,
) -> list[DnsProbeObservation]:
    """Run N uncached random-subdomain DNS leak probes and enrich observed resolvers."""
    observations: list[DnsProbeObservation] = []
    seen_meta: dict[str, IpMetadata] = {}

    def lookup(ip_str: str) -> IpMetadata | None:
        if ip_str in seen_meta:
            return seen_meta[ip_str]
        try:
            meta = meta_lookup(ip_str) if meta_lookup else fetch_ip_metadata(ip_str, proxies=proxies, timeout=timeout)
            seen_meta[ip_str] = meta
            return meta
        except SafeProxyError:
            return None

    for _ in range(max(1, probes)):
        token = secrets.token_hex(16)  # 32 hex chars required by edns.ip-api.com
        url = EDNS_PROBE_TEMPLATE.format(token=token)
        data = _http_get_json(url, proxies=proxies, timeout=timeout)
        dns_obj = data.get("dns")
        if not isinstance(dns_obj, dict) or not isinstance(dns_obj.get("ip"), str):
            raise SafeProxyError("dns_probe_invalid", "DNS probe did not return valid resolver IP data")
        dns_ip = str(ip_address(dns_obj["ip"].strip()))
        dns_geo = str(dns_obj.get("geo") or "")

        edns_ip = ""
        edns_geo = ""
        edns_meta = None
        edns_obj = data.get("edns")
        if isinstance(edns_obj, dict) and isinstance(edns_obj.get("ip"), str):
            try:
                edns_ip = str(ip_address(edns_obj["ip"].strip()))
                edns_geo = str(edns_obj.get("geo") or "")
                edns_meta = lookup(edns_ip)
            except ValueError:
                edns_ip = ""

        observations.append(
            DnsProbeObservation(
                dns_ip=dns_ip,
                dns_geo=dns_geo,
                dns_meta=lookup(dns_ip),
                edns_ip=edns_ip,
                edns_geo=edns_geo,
                edns_meta=edns_meta,
            )
        )

    return observations


def evaluate_strict_dns_policy(
    *,
    local_exit: IpMetadata,
    local_dns_observations: list[DnsProbeObservation],
    proxy_exit: IpMetadata,
    proxied_dns_observations: list[DnsProbeObservation],
) -> StrictDnsGuardResult:
    """Pure, deterministic 100% Strict + Authentic DNS Leak Evaluator (easy to unit-test)."""
    checked_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    reasons: list[str] = []
    diagnostics: list[str] = []

    local_dns_ips = {obs.dns_ip for obs in local_dns_observations}
    local_edns_ips = {obs.edns_ip for obs in local_dns_observations if obs.edns_ip}
    local_dns_asns = {obs.dns_meta.asn for obs in local_dns_observations if obs.dns_meta and obs.dns_meta.asn}
    local_all_ips = local_dns_ips | local_edns_ips | {local_exit.ip}
    local_redacted = sorted({redact_ip(ip) for ip in (local_dns_ips | local_edns_ips)})

    # 1. Fail-closed if no authentic DNS observations were captured
    if not proxied_dns_observations:
        reasons.append("DNS_CHECK_UNVERIFIED")
        diagnostics.append("No live DNS resolver observations returned through proxy (fail-closed block).")

    # 2. Exit IP must differ from local direct IP
    if proxy_exit.ip == local_exit.ip:
        reasons.append("LOCAL_IP_LEAK")
        diagnostics.append("Proxy exit IP matches your direct local IP.")

    # 3. Exit metadata must have country + hoster identity for strict authentic matching
    if not proxy_exit.country_code or (proxy_exit.asn is None and not proxy_exit.org and not proxy_exit.isp):
        reasons.append("EXIT_METADATA_UNVERIFIED")
        diagnostics.append("Could not authenticate proxy exit country/ASN/hoster metadata (fail-closed block).")

    different_country_from_local = (
        bool(local_exit.country_code)
        and bool(proxy_exit.country_code)
        and local_exit.country_code != proxy_exit.country_code
    )

    for idx, obs in enumerate(proxied_dns_observations, start=1):
        # 4a. Direct local DNS IP overlap
        if obs.dns_ip in local_all_ips or (obs.edns_ip and obs.edns_ip in local_all_ips):
            reasons.append("LOCAL_DNS_LEAK")
            diagnostics.append(f"Probe #{idx}: Observed DNS/EDNS IP matches your direct local DNS or local IP.")
            continue

        # 4b. EDNS Client Subnet leak check (if EDNS is present, it MUST belong to proxy exit, NEVER local!)
        if obs.edns_ip:
            if same_ipv4_slash24(obs.edns_ip, local_exit.ip):
                reasons.append("LOCAL_EDNS_LEAK")
                diagnostics.append(f"Probe #{idx}: EDNS Client Subnet matches your local direct IP subnet.")
            elif obs.edns_meta is None:
                reasons.append("DNS_CHECK_UNVERIFIED")
                diagnostics.append(f"Probe #{idx}: Could not verify EDNS Client Subnet metadata (fail-closed).")
            else:
                if different_country_from_local and obs.edns_meta.country_code == local_exit.country_code:
                    reasons.append("LOCAL_EDNS_LEAK")
                    diagnostics.append(f"Probe #{idx}: EDNS Client Subnet leaked your local country ({local_exit.country_code}).")
                elif not hoster_matches(proxy_exit, obs.edns_meta, obs.edns_geo):
                    reasons.append("EDNS_HOSTER_MISMATCH")
                    diagnostics.append(
                        f"Probe #{idx}: EDNS subnet hoster ({obs.edns_meta.org or obs.edns_meta.isp}) "
                        f"does not match proxy exit hoster ({proxy_exit.org or proxy_exit.isp})."
                    )

        # 4c. Resolver metadata must exist (fail-closed)
        if obs.dns_meta is None:
            reasons.append("DNS_CHECK_UNVERIFIED")
            diagnostics.append(f"Probe #{idx}: Could not authenticate DNS resolver metadata (fail-closed).")
            continue

        # 4d. Local country/ASN leak when proxy is in another country
        if different_country_from_local:
            if obs.dns_meta.country_code == local_exit.country_code:
                reasons.append("LOCAL_DNS_LEAK")
                diagnostics.append(
                    f"Probe #{idx}: DNS resolver is in your local country ({local_exit.country_code}) "
                    f"instead of proxy exit country ({proxy_exit.country_code})."
                )
            elif local_exit.asn is not None and obs.dns_meta.asn == local_exit.asn:
                reasons.append("LOCAL_DNS_LEAK")
                diagnostics.append(f"Probe #{idx}: DNS resolver belongs to your local ISP ASN (AS{local_exit.asn}).")
            elif obs.dns_meta.asn in local_dns_asns and not hoster_matches(proxy_exit, obs.dns_meta, obs.dns_geo):
                reasons.append("LOCAL_DNS_LEAK")
                diagnostics.append(f"Probe #{idx}: DNS resolver ASN (AS{obs.dns_meta.asn}) matches your local DNS baseline.")

        # 4e. Strict Country Match: DNS resolver country MUST match proxy exit country
        if proxy_exit.country_code and obs.dns_meta.country_code != proxy_exit.country_code:
            reasons.append("DNS_COUNTRY_MISMATCH")
            diagnostics.append(
                f"Probe #{idx}: DNS resolver country ({obs.dns_meta.country_code or 'unknown'}) "
                f"does not match proxy exit country ({proxy_exit.country_code})."
            )

        # 4f. 100% STRICT Authentic Hoster/ISP Match: DNS resolver MUST merge/match proxy exit's hoster/ASN
        if not hoster_matches(proxy_exit, obs.dns_meta, obs.dns_geo):
            reasons.append("DNS_HOSTER_MISMATCH")
            diagnostics.append(
                f"Probe #{idx}: DNS resolver hoster ({obs.dns_meta.org or obs.dns_meta.isp or obs.dns_geo}, "
                f"AS{obs.dns_meta.asn or '?'}) does NOT match proxy exit hoster "
                f"({proxy_exit.org or proxy_exit.isp}, AS{proxy_exit.asn or '?'})."
            )

    dedup_reasons = list(dict.fromkeys(reasons))
    allowed = len(dedup_reasons) == 0
    if allowed:
        diagnostics.append(
            f"PASS: All {len(proxied_dns_observations)} live DNS probes matched proxy exit hoster "
            f"({proxy_exit.org or proxy_exit.isp}, AS{proxy_exit.asn or '?'}, {proxy_exit.country_code}) "
            "with zero local DNS/EDNS leaks."
        )

    return StrictDnsGuardResult(
        allowed=allowed,
        action="ALLOW" if allowed else "BLOCK",
        checked_at_utc=checked_at,
        block_reasons=dedup_reasons,
        exit_profile=proxy_exit,
        local_baseline_exit=local_exit,
        proxied_dns_observations=proxied_dns_observations,
        local_dns_ips_redacted=local_redacted,
        diagnostics=diagnostics,
    )


def run_strict_dns_guard(
    proxy: ProxyConfig,
    *,
    probes: int = 3,
    local_probes: int = 2,
    timeout: tuple[float, float] = (DEFAULT_CONNECT_TIMEOUT, DEFAULT_READ_TIMEOUT),
    ip_check_url: str = DEFAULT_IP_CHECK_URL,
) -> StrictDnsGuardResult:
    """Execute live 100% strict + authentic DNS leak verification and return ALLOW or BLOCK."""
    checked_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    proxies = proxy.requests_proxies()

    try:
        # Step 1: Direct baseline (local IP + local DNS resolvers)
        local_ip = fetch_exit_ip(None, timeout=timeout, ip_check_url=ip_check_url)
        local_meta = fetch_ip_metadata(local_ip, proxies=None, timeout=timeout)
        local_dns = probe_live_dns(None, timeout=timeout, probes=local_probes)

        # Step 2: Proxied exit IP + authentic exit metadata + live uncached DNS probes
        proxy_ip = fetch_exit_ip(proxies, timeout=timeout, ip_check_url=ip_check_url)
        proxy_meta = fetch_ip_metadata(proxy_ip, proxies=proxies, timeout=timeout)
        proxied_dns = probe_live_dns(proxies, timeout=timeout, probes=probes)

        return evaluate_strict_dns_policy(
            local_exit=local_meta,
            local_dns_observations=local_dns,
            proxy_exit=proxy_meta,
            proxied_dns_observations=proxied_dns,
        )
    except SafeProxyError as exc:
        # Fail-closed: ANY error during DNS verification results in BLOCK!
        return StrictDnsGuardResult(
            allowed=False,
            action="BLOCK",
            checked_at_utc=checked_at,
            block_reasons=[exc.code.upper(), "DNS_CHECK_UNVERIFIED"],
            diagnostics=[f"Fail-closed BLOCK: {exc.message}"],
        )
