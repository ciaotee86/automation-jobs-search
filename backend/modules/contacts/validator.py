"""Email syntax and domain/MX plausibility validation without probe sending."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import dns.exception
import dns.resolver

from backend.modules.contacts.suppression import extract_email_domain, normalize_email

MxResolver = Callable[[str], Sequence[str]]

_EMAIL_SYNTAX_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"[A-Za-z]{2,63}$"
)
_DISALLOWED_DOMAINS = frozenset({"localhost", "localhost.localdomain"})
_DISALLOWED_TLDS = frozenset({"local", "internal", "localhost", "invalid", "arpa"})


@dataclass(slots=True)
class EmailValidationResult:
    """Outcome of passive email syntax and MX plausibility verification."""

    valid: bool
    email_normalized: str
    domain: str
    mx_hosts: list[str] = field(default_factory=list)
    verification_method: str = "syntax_and_mx"
    error_reason: str | None = None


def validate_email_syntax(email: str) -> tuple[bool, str, str | None]:
    """Validate email address syntax strictly without network calls."""
    normalized = normalize_email(email)
    if not normalized:
        return False, "", "Empty email address."
    if len(normalized) > 320:
        return False, normalized, "Email address exceeds 320 characters."
    if ".." in normalized:
        return False, normalized, "Email address contains consecutive dots."
    if not _EMAIL_SYNTAX_RE.match(normalized):
        return False, normalized, "Email address failed RFC syntax validation."

    local_part, domain = normalized.rsplit("@", 1)
    if local_part.startswith(".") or local_part.endswith("."):
        return False, normalized, "Email local-part cannot start or end with a dot."
    if domain in _DISALLOWED_DOMAINS:
        return False, normalized, f"Disallowed domain '{domain}'."
    tld = domain.rsplit(".", 1)[-1]
    if tld in _DISALLOWED_TLDS:
        return False, normalized, f"Disallowed top-level domain '.{tld}'."
    return True, normalized, None


def default_mx_resolver(domain: str) -> list[str]:
    """Resolve MX records via dnspython (passive DNS check, never sends probe emails)."""
    resolver = dns.resolver.Resolver()
    resolver.lifetime = 3.0
    resolver.timeout = 2.0
    try:
        answers = resolver.resolve(domain, "MX")
    except (
        dns.resolver.NXDOMAIN,
        dns.resolver.NoAnswer,
        dns.resolver.NoNameservers,
        dns.exception.Timeout,
        dns.exception.DNSException,
    ):
        return []

    hosts: list[str] = []
    for rdata in answers:
        exchange = str(getattr(rdata, "exchange", "")).strip().rstrip(".").lower()
        if exchange and exchange != ".":
            hosts.append(exchange)
    return hosts


def validate_email_syntax_and_mx(
    email: str,
    *,
    mx_resolver: MxResolver | None = None,
) -> EmailValidationResult:
    """Validate email syntax and domain MX plausibility using injectable resolver."""
    syntax_ok, normalized, syntax_err = validate_email_syntax(email)
    domain = extract_email_domain(normalized)
    if not syntax_ok:
        return EmailValidationResult(
            valid=False,
            email_normalized=normalized,
            domain=domain,
            verification_method="syntax_invalid",
            error_reason=syntax_err or "Invalid email syntax.",
        )

    resolver_fn = mx_resolver or default_mx_resolver
    try:
        mx_hosts = [str(h).strip().rstrip(".").lower() for h in resolver_fn(domain) if str(h).strip()]
    except Exception as exc:
        return EmailValidationResult(
            valid=False,
            email_normalized=normalized,
            domain=domain,
            verification_method="mx_lookup_failed",
            error_reason=f"DNS MX lookup failed: {exc}",
        )

    if not mx_hosts:
        return EmailValidationResult(
            valid=False,
            email_normalized=normalized,
            domain=domain,
            mx_hosts=[],
            verification_method="mx_invalid",
            error_reason=f"No MX records found for domain '{domain}'.",
        )

    return EmailValidationResult(
        valid=True,
        email_normalized=normalized,
        domain=domain,
        mx_hosts=mx_hosts,
        verification_method="evidence_plus_mx",
        error_reason=None,
    )
