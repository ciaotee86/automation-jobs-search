"""Outbound URL and SSRF validation guards for source onboarding and fetching."""

from __future__ import annotations

import ipaddress
import re
import socket
from collections.abc import Callable, Sequence
from typing import Any
from urllib.parse import urlsplit

import httpx

from backend.core.errors import PolicyViolationError

_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
    }
)
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")


class SSRFBlockedError(PolicyViolationError):
    """Raised when an outbound URL targets a disallowed scheme, host, or non-public IP."""

    code = "SSRF_BLOCKED"
    default_message = "Outbound URL blocked by SSRF security policy."


def is_disallowed_ip(ip_str: str) -> bool:
    """Return True if the IP address is non-public (private, loopback, link-local, etc.)."""
    addr = ipaddress.ip_address(ip_str.strip())
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [addr]
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        candidates.append(addr.ipv4_mapped)

    for candidate in candidates:
        if (
            not candidate.is_global
            or candidate.is_private
            or candidate.is_loopback
            or candidate.is_link_local
            or candidate.is_reserved
            or candidate.is_multicast
            or candidate.is_unspecified
        ):
            return True
    return False


def _default_dns_resolver(hostname: str) -> Sequence[str]:
    infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr:
            ips.append(str(sockaddr[0]))
    return ips


def validate_outbound_url(
    url: str,
    *,
    allow_http: bool = True,
    resolver: Callable[[str], Sequence[str]] | None = None,
    resolve_dns: bool = True,
    strict_dns: bool = False,
) -> str:
    """Validate an outbound URL against SSRF rules and return the normalized URL string.

    - Allows only ``http`` / ``https`` (or ``https`` only if ``allow_http=False``).
    - Rejects embedded credentials (``user:pass@host``).
    - Rejects ``localhost``, ``*.local``, ``*.internal``, and cloud metadata hostnames.
    - Rejects private, loopback, link-local, CGNAT, multicast, reserved, and unspecified IPs
      for both IP literals and DNS-resolved addresses.
    """
    if not isinstance(url, str) or not url.strip():
        raise SSRFBlockedError("Outbound URL must be a non-empty string.")

    cleaned = url.strip()
    try:
        parsed = urlsplit(cleaned)
    except ValueError as exc:
        raise SSRFBlockedError("Malformed outbound URL.") from exc

    scheme = parsed.scheme.lower()
    allowed_schemes = {"https", "http"} if allow_http else {"https"}
    if scheme not in allowed_schemes:
        raise SSRFBlockedError(
            f"Disallowed URL scheme '{scheme}'.",
            details={"scheme": scheme},
        )

    if parsed.username is not None or parsed.password is not None:
        raise SSRFBlockedError("Outbound URLs must not contain embedded credentials.")

    raw_host = parsed.hostname
    if not raw_host:
        raise SSRFBlockedError("Outbound URL must include a valid hostname.")
    if "%" in raw_host:
        raise SSRFBlockedError(
            "Outbound URL hostname must not contain '%' characters.",
            details={"hostname": raw_host},
        )

    hostname = raw_host.strip().rstrip(".").lower()
    if not hostname:
        raise SSRFBlockedError("Outbound URL hostname must not be empty.")

    if hostname in _BLOCKED_HOSTNAMES or any(hostname.endswith(sfx) for sfx in _BLOCKED_SUFFIXES):
        raise SSRFBlockedError(
            f"Hostname '{hostname}' is blocked by SSRF policy.",
            details={"hostname": hostname},
        )

    # Check if hostname is already an IP literal (IPv4 or IPv6 without brackets).
    try:
        ip_obj = ipaddress.ip_address(hostname)
    except ValueError:
        ip_obj = None

    if ip_obj is None and (
        hostname.isdigit()
        or re.fullmatch(r"(?:0x[0-9a-f]+|0[0-7]+|\d+)(?:\.(?:0x[0-9a-f]+|0[0-7]+|\d+)){0,3}", hostname)
    ):
        raise SSRFBlockedError(
            f"Non-standard numeric IPv4 hostname '{hostname}' is blocked by SSRF policy.",
            details={"hostname": hostname},
        )

    if ip_obj is not None:
        if is_disallowed_ip(str(ip_obj)):
            raise SSRFBlockedError(
                f"Target IP '{ip_obj}' is in a disallowed non-public range.",
                details={"ip": str(ip_obj)},
            )
        return cleaned

    # Domain name: verify via custom DNS hook or system resolver.
    if resolve_dns or resolver is not None:
        resolve_fn = resolver or _default_dns_resolver
        try:
            resolved_ips = list(resolve_fn(hostname))
        except OSError as exc:
            if strict_dns or resolver is not None:
                raise SSRFBlockedError(
                    f"DNS resolution failed for '{hostname}'.",
                    details={"hostname": hostname},
                ) from exc
            return cleaned

        if (strict_dns or resolver is not None) and not resolved_ips:
            raise SSRFBlockedError(
                f"DNS resolution returned no addresses for '{hostname}'.",
                details={"hostname": hostname},
            )

        for ip_str in resolved_ips:
            try:
                if is_disallowed_ip(ip_str):
                    raise SSRFBlockedError(
                        f"Resolved IP '{ip_str}' for '{hostname}' is in a disallowed range.",
                        details={"hostname": hostname, "ip": ip_str},
                    )
            except ValueError as exc:
                raise SSRFBlockedError(
                    f"Invalid resolved IP '{ip_str}' for '{hostname}'.",
                    details={"hostname": hostname},
                ) from exc

    return cleaned


def validate_outbound_url_strict(
    url: str,
    *,
    allow_http: bool = True,
    resolver: Callable[[str], Sequence[str]] | None = None,
) -> str:
    """Validate an outbound URL with strict DNS resolution (fail closed on DNS failure)."""
    return validate_outbound_url(
        url,
        allow_http=allow_http,
        resolver=resolver,
        resolve_dns=True,
        strict_dns=True,
    )


def create_ssrf_safe_async_client(
    *,
    timeout: float = 15.0,
    allow_http: bool = True,
    resolver: Callable[[str], Sequence[str]] | None = None,
    **client_kwargs: Any,
) -> httpx.AsyncClient:
    """Create an httpx.AsyncClient with follow_redirects=False and per-request strict SSRF checks."""

    async def _ssrf_request_hook(request: httpx.Request) -> None:
        validate_outbound_url_strict(
            str(request.url),
            allow_http=allow_http,
            resolver=resolver,
        )

    existing_hooks = dict(client_kwargs.pop("event_hooks", None) or {})
    request_hooks = list(existing_hooks.get("request") or [])
    request_hooks.insert(0, _ssrf_request_hook)
    existing_hooks["request"] = request_hooks
    client_kwargs["follow_redirects"] = False
    return httpx.AsyncClient(
        timeout=timeout,
        event_hooks=existing_hooks,
        **client_kwargs,
    )
