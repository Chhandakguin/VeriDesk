"""Outbound source URL security and SSRF validation guards (§9, §10)."""

from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import socket
from typing import Callable
from urllib.parse import urlparse

from backend.app.sources.registry import SourceRightsError, SourceRightsRegister

ALLOWLISTED_URL_SOURCE_MAP: dict[str, str] = {
    "www.sec.gov": "sec_edgar",
    "data.sec.gov": "sec_edgar",
}

MAX_URL_REDIRECT_HOPS = 2


class UrlSecurityError(ValueError):
    """Fail-closed URL validation or disabled-fetch error with HTTP mapping metadata."""

    def __init__(self, message: str, *, status_code: int = 422, code: str = "URL_NOT_ALLOWLISTED") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


@dataclass(frozen=True)
class ValidatedHttpsTarget:
    """Validated HTTPS URL target paired with resolved global IP addresses."""

    normalized_url: str
    hostname: str
    source_id: str
    resolved_ips: tuple[str, ...]


def is_globally_routable_ip(raw_ip: str) -> bool:
    """Return True iff raw_ip (including mapped IPv6) is a public global unicast IP."""
    candidate = raw_ip.strip()
    if candidate.startswith("[") and candidate.endswith("]"):
        candidate = candidate[1:-1]
    try:
        addr = ipaddress.ip_address(candidate)
    except ValueError:
        return False

    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped

    return (
        addr.is_global
        and not addr.is_private
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_multicast
        and not addr.is_reserved
        and not addr.is_unspecified
    )


def _default_dns_resolver(hostname: str) -> list[str]:
    infos = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos if info[4]})


def validate_outbound_https_url(
    raw_url: str,
    *,
    enable_url_fetch: bool,
    register: SourceRightsRegister,
    dns_resolver: Callable[[str], list[str]] | None = None,
) -> ValidatedHttpsTarget:
    """Validate an optional source_url before any DNS or outbound socket activity.

    Checks protocol, credentials, port, IP-literal SSRF, domain allowlist,
    SourceRightsRegister retrieval permission, deployment URL-fetch gate,
    and resolved global IPs.
    """
    candidate = raw_url.strip()
    if not candidate or len(candidate) > 512:
        raise UrlSecurityError("Invalid source_url length.", status_code=422, code="URL_NOT_ALLOWLISTED")

    try:
        parsed = urlparse(candidate)
    except ValueError as exc:
        raise UrlSecurityError("Malformed source_url.", status_code=422, code="URL_NOT_ALLOWLISTED") from exc

    if (parsed.scheme or "").lower() != "https":
        raise UrlSecurityError("Only https:// source_url values are permitted.", status_code=422, code="URL_NOT_ALLOWLISTED")

    if parsed.username is not None or parsed.password is not None:
        raise UrlSecurityError("Embedded credentials in source_url are forbidden.", status_code=422, code="URL_NOT_ALLOWLISTED")

    try:
        port = parsed.port
    except ValueError as exc:
        raise UrlSecurityError("Invalid port in source_url.", status_code=422, code="URL_NOT_ALLOWLISTED") from exc
    if port is not None and port != 443:
        raise UrlSecurityError("Only standard HTTPS port 443 is permitted.", status_code=422, code="URL_NOT_ALLOWLISTED")

    hostname = (parsed.hostname or "").lower().rstrip(".")
    if not hostname:
        raise UrlSecurityError("Missing hostname in source_url.", status_code=422, code="URL_NOT_ALLOWLISTED")

    # Reject raw IP literals unconditionally (prevents loopback, link-local, or mapped-IPv6 bypasses).
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        raise UrlSecurityError("Raw IP literals are not permitted in source_url.", status_code=422, code="URL_NOT_ALLOWLISTED")

    source_id = ALLOWLISTED_URL_SOURCE_MAP.get(hostname)
    if source_id is None:
        raise UrlSecurityError(
            f"Domain '{hostname}' is not in the allowlisted regulatory source domains.",
            status_code=422,
            code="URL_NOT_ALLOWLISTED",
        )

    try:
        register.require_operation_permitted(source_id, "retrieval")
    except SourceRightsError as exc:
        raise UrlSecurityError(
            f"Retrieval rights deny URL fetching for source '{source_id}' ({exc.state}).",
            status_code=403,
            code="SOURCE_RIGHTS_DENIED",
        ) from exc

    if not enable_url_fetch:
        raise UrlSecurityError(
            "Outbound URL fetching is disabled in this deployment; use validated local snapshots or clear source_url.",
            status_code=403,
            code="SOURCE_RIGHTS_DENIED",
        )

    resolver = dns_resolver or _default_dns_resolver
    try:
        resolved = resolver(hostname)
    except OSError as exc:
        raise UrlSecurityError("Unable to resolve source_url hostname.", status_code=422, code="URL_NOT_ALLOWLISTED") from exc

    if not resolved or any(not is_globally_routable_ip(ip) for ip in resolved):
        raise UrlSecurityError(
            "Resolved address for source_url failed SSRF global-IP check.",
            status_code=422,
            code="URL_NOT_ALLOWLISTED",
        )

    return ValidatedHttpsTarget(
        normalized_url=candidate,
        hostname=hostname,
        source_id=source_id,
        resolved_ips=tuple(resolved),
    )


def validate_redirect_hop(
    location: str,
    *,
    hop_count: int,
    enable_url_fetch: bool,
    register: SourceRightsRegister,
    dns_resolver: Callable[[str], list[str]] | None = None,
) -> ValidatedHttpsTarget:
    """Re-validate redirect targets against hop limits, allowlists, and SSRF checks."""
    if hop_count > MAX_URL_REDIRECT_HOPS:
        raise UrlSecurityError("Exceeded maximum redirect hop limit.", status_code=422, code="URL_NOT_ALLOWLISTED")
    return validate_outbound_https_url(
        location,
        enable_url_fetch=enable_url_fetch,
        register=register,
        dns_resolver=dns_resolver,
    )
