"""Deterministic hard-filter rules for geography, work mode, and contract eligibility."""

from __future__ import annotations

import re

from pydantic import BaseModel

from backend.db.models.enums import EngagementType, RemoteStatus
from backend.modules.normalization.normalizer import normalize_country_code

EUROPEAN_COUNTRY_CODES: frozenset[str] = frozenset(
    {
        "EU",
        "GB",
        "DE",
        "FR",
        "NL",
        "ES",
        "IT",
        "PT",
        "IE",
        "PL",
        "SE",
        "NO",
        "DK",
        "FI",
        "CH",
        "AT",
        "BE",
        "CZ",
        "RO",
        "HU",
        "GR",
        "EE",
        "LV",
        "LT",
        "LU",
        "BG",
        "HR",
        "SK",
        "SI",
        "CY",
        "MT",
        "IS",
        "UA",
        "RS",
        "AL",
        "BA",
        "ME",
        "MK",
        "MD",
        "AD",
        "LI",
        "MC",
        "SM",
        "VA",
    }
)

APPROVED_MARKET_COUNTRY_CODES: frozenset[str] = (
    frozenset({"US", "CA", "AU", "VN"}) | EUROPEAN_COUNTRY_CODES
)

MIDDLE_EAST_COUNTRY_CODES: frozenset[str] = frozenset(
    {
        "AE",
        "SA",
        "QA",
        "KW",
        "BH",
        "OM",
        "IL",
        "JO",
        "LB",
        "IQ",
        "IR",
        "TR",
        "EG",
        "YE",
        "SY",
        "PS",
    }
)

EXCLUDED_COUNTRY_CODES: frozenset[str] = frozenset({"IN", "JP"}) | MIDDLE_EAST_COUNTRY_CODES

_NEGATION_PREFIX_RE = re.compile(
    r"(?i)(?:not|no|never|without|non|isn't|aren't|0%\s*)\s+$"
)

_EXPLICIT_EXCLUDED_LOCATION_PHRASE_RE = re.compile(
    r"(?i)\b(?:location\s*[:\-]|based\s+in|located\s+in|residents?\s+of|citizens?\s+of|"
    r"only\s+(?:in|from)|must\s+be\s+in|onsite\s+in|in)\s+"
    r"(India|Japan|Middle\s+East|UAE|United\s+Arab\s+Emirates|Dubai|Abu\s+Dhabi|"
    r"Saudi\s+Arabia|KSA|Qatar|Kuwait|Bahrain|Oman|Israel|Jordan|Lebanon|Iraq|Iran|"
    r"Turkey|Türkiye|Egypt|Yemen|Syria|Palestine)\b"
)

_EXPLICIT_EXCLUDED_REGION_RE = re.compile(
    r"(?i)\b(Middle\s+East(?:\s+only)?)\b"
)

_FULL_TIME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\bfull[\s-]?time\b"),
    re.compile(r"(?i)\bpermanent\s+(?:employee|role|position|staff|hire)\b"),
    re.compile(r"(?i)\bW-?2\s+(?:only|employee|full[\s-]?time)\b"),
    re.compile(r"(?i)\bFTE\b"),
)

_ONSITE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\bon[\s-]?site\b"),
    re.compile(r"(?i)\bonsite\b"),
    re.compile(r"(?i)\bin[\s-]?office\b"),
    re.compile(r"(?i)\bmust\s+(?:work|be)\s+(?:in|from)\s+(?:the\s+)?office\b"),
)

_RELOCATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\brelocat(?:e|ion)\s+(?:is\s+)?(?:required|mandatory|necessary)\b"),
    re.compile(r"(?i)\bmust\s+relocate\b"),
    re.compile(r"(?i)\bwilling\s+to\s+relocate\b"),
    re.compile(r"(?i)\brequire[sd]?\s+relocation\b"),
)

_TRAVEL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\btravel\s+(?:is\s+)?(?:required|mandatory|expected)\b"),
    re.compile(r"(?i)\b(?:[1-9]\d?)%\s+(?:domestic|international|on-?site|client\s+)?travel\b"),
    re.compile(r"(?i)\bmust\s+(?:be\s+able\s+to\s+)?travel\b"),
    re.compile(r"(?i)\brequire[sd]?\s+(?:frequent|regular|extensive\s+)?travel\b"),
)

_REMOTE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\b100%\s+remote\b"),
    re.compile(r"(?i)\bfully\s+remote\b"),
    re.compile(r"(?i)\bremote[\s-]+only\b"),
    re.compile(r"(?i)\bwork\s+from\s+anywhere\b"),
    re.compile(r"(?i)\bremote\b"),
)

_ENGAGEMENT_PATTERNS: tuple[tuple[EngagementType, re.Pattern[str]], ...] = (
    (EngagementType.FREELANCE, re.compile(r"(?i)\bfreelance(?:r)?\b")),
    (EngagementType.CONTRACT, re.compile(r"(?i)\bcontract(?:or|ing)?\b")),
    (EngagementType.PROJECT, re.compile(r"(?i)\bproject[\s-]based\b|\bshort[\s-]?term\s+project\b")),
    (EngagementType.PART_TIME, re.compile(r"(?i)\bpart[\s-]?time\b")),
)


class RuleFinding(BaseModel):
    """Deterministic rule match carrying evidence span and target field."""

    rule_code: str
    evidence_type: str
    field_name: str
    quoted_text: str
    is_rejection: bool = True


def _extract_non_negated_match(
    text: str,
    patterns: tuple[re.Pattern[str], ...],
) -> str | None:
    if not text:
        return None
    for pattern in patterns:
        for match in pattern.finditer(text):
            prefix = text[max(0, match.start() - 24) : match.start()]
            if _NEGATION_PREFIX_RE.search(prefix):
                continue
            return match.group(0)
    return None


def detect_excluded_market(
    *,
    country_code: str | None,
    location_text: str | None,
    title: str,
    description: str,
) -> RuleFinding | None:
    """Detect excluded or non-target geography using explicit evidence only.

    Hard-rejects explicit countries outside APPROVED_MARKET_COUNTRY_CODES (as well as
    EXCLUDED_COUNTRY_CODES and explicit Middle East / excluded region phrases).
    Never infers country from client name or post language; missing/unspecified stays UNKNOWN.
    """
    if country_code:
        upper_cc = country_code.strip().upper()
        if upper_cc in EXCLUDED_COUNTRY_CODES or upper_cc not in APPROVED_MARKET_COUNTRY_CODES:
            return RuleFinding(
                rule_code="EXCLUDED_MARKET",
                evidence_type="location",
                field_name="country_code",
                quoted_text=location_text or upper_cc,
            )

    if location_text:
        loc_cc = normalize_country_code(location_text)
        if loc_cc is not None and (
            loc_cc in EXCLUDED_COUNTRY_CODES or loc_cc not in APPROVED_MARKET_COUNTRY_CODES
        ):
            return RuleFinding(
                rule_code="EXCLUDED_MARKET",
                evidence_type="location",
                field_name="location_text",
                quoted_text=location_text,
            )
        if _EXPLICIT_EXCLUDED_REGION_RE.search(location_text):
            return RuleFinding(
                rule_code="EXCLUDED_MARKET",
                evidence_type="location",
                field_name="location_text",
                quoted_text=location_text,
            )

    combined = f"{title}\n{description}"
    phrase_match = _EXPLICIT_EXCLUDED_LOCATION_PHRASE_RE.search(combined)
    if phrase_match:
        return RuleFinding(
            rule_code="EXCLUDED_MARKET",
            evidence_type="location",
            field_name="description",
            quoted_text=phrase_match.group(0),
        )

    region_match = _EXPLICIT_EXCLUDED_REGION_RE.search(combined)
    if region_match:
        prefix = combined[max(0, region_match.start() - 24) : region_match.start()]
        if not _NEGATION_PREFIX_RE.search(prefix):
            return RuleFinding(
                rule_code="EXCLUDED_MARKET",
                evidence_type="location",
                field_name="description",
                quoted_text=region_match.group(0),
            )

    return None


def detect_hard_reject_rules(
    *,
    title: str,
    description: str,
    country_code: str | None,
    location_text: str | None,
    remote_status: RemoteStatus,
    engagement_type: EngagementType,
) -> list[RuleFinding]:
    """Evaluate all deterministic hard-rejection rules and return evidence-backed findings."""
    findings: list[RuleFinding] = []
    combined = f"{title}\n{description}"

    geo_finding = detect_excluded_market(
        country_code=country_code,
        location_text=location_text,
        title=title,
        description=description,
    )
    if geo_finding is not None:
        findings.append(geo_finding)

    if engagement_type == EngagementType.FULL_TIME:
        findings.append(
            RuleFinding(
                rule_code="FULL_TIME_ROLE",
                evidence_type="contract_type",
                field_name="engagement_type",
                quoted_text=EngagementType.FULL_TIME.value,
            )
        )
    else:
        ft_match = _extract_non_negated_match(combined, _FULL_TIME_PATTERNS)
        if ft_match is not None:
            findings.append(
                RuleFinding(
                    rule_code="FULL_TIME_ROLE",
                    evidence_type="contract_type",
                    field_name="description",
                    quoted_text=ft_match,
                )
            )

    if remote_status == RemoteStatus.ONSITE:
        findings.append(
            RuleFinding(
                rule_code="ONSITE_REQUIRED",
                evidence_type="remote_requirement",
                field_name="remote_status",
                quoted_text=RemoteStatus.ONSITE.value,
            )
        )
    else:
        onsite_match = _extract_non_negated_match(combined, _ONSITE_PATTERNS)
        if onsite_match is not None:
            findings.append(
                RuleFinding(
                    rule_code="ONSITE_REQUIRED",
                    evidence_type="remote_requirement",
                    field_name="description",
                    quoted_text=onsite_match,
                )
            )

    reloc_match = _extract_non_negated_match(combined, _RELOCATION_PATTERNS)
    if reloc_match is not None:
        findings.append(
            RuleFinding(
                rule_code="RELOCATION_REQUIRED",
                evidence_type="remote_requirement",
                field_name="description",
                quoted_text=reloc_match,
            )
        )

    travel_match = _extract_non_negated_match(combined, _TRAVEL_PATTERNS)
    if travel_match is not None:
        findings.append(
            RuleFinding(
                rule_code="TRAVEL_REQUIRED",
                evidence_type="remote_requirement",
                field_name="description",
                quoted_text=travel_match,
            )
        )

    return findings


def detect_remote_status(
    *,
    title: str,
    description: str,
    location_text: str | None,
    current_status: RemoteStatus,
) -> tuple[RemoteStatus, str | None]:
    """Infer explicit REMOTE status with quote span; keep UNKNOWN if absent."""
    if current_status == RemoteStatus.ONSITE:
        return RemoteStatus.ONSITE, RemoteStatus.ONSITE.value

    combined = f"{title}\n{description}\n{location_text or ''}"
    onsite_match = _extract_non_negated_match(combined, _ONSITE_PATTERNS)
    if onsite_match is not None:
        return RemoteStatus.ONSITE, onsite_match

    remote_match = _extract_non_negated_match(combined, _REMOTE_PATTERNS)
    if remote_match is not None:
        return RemoteStatus.REMOTE, remote_match

    if current_status != RemoteStatus.UNKNOWN:
        return current_status, None
    return RemoteStatus.UNKNOWN, None


def detect_engagement_type(
    *,
    title: str,
    description: str,
    current_type: EngagementType,
) -> tuple[EngagementType, str | None]:
    """Detect explicit freelance/contract/project/part-time or full-time signal; else UNKNOWN."""
    if current_type == EngagementType.FULL_TIME:
        return EngagementType.FULL_TIME, EngagementType.FULL_TIME.value

    combined = f"{title}\n{description}"
    ft_match = _extract_non_negated_match(combined, _FULL_TIME_PATTERNS)
    if ft_match is not None:
        return EngagementType.FULL_TIME, ft_match

    for eng_type, pattern in _ENGAGEMENT_PATTERNS:
        match = pattern.search(combined)
        if match:
            return eng_type, match.group(0)

    if current_type != EngagementType.UNKNOWN:
        return current_type, None
    return EngagementType.UNKNOWN, None
