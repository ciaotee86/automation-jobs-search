"""Deterministic hard-filter rules for geography, work mode, and contract eligibility."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import re

from pydantic import BaseModel

from backend.db.models.enums import (
    DeliveryMode,
    DurationBucket,
    EligibilityStatus,
    EmploymentTerm,
    EngagementModel,
    EngagementType,
    RemoteStatus,
    ScopeType,
)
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
    r"(?i)(?:"
    r"(?:not|never|isn't|aren't|is\s+not|are\s+not|rather\s+than|instead\s+of)"
    r"(?:\s+(?:looking\s+for|hiring|seeking|being|be))?"
    r"(?:\s+(?:a|an|the|any|strictly|purely|truly))*\s+"
    r"|(?:no|without|0%)\s+(?:(?:a|an|the|any)\s+)?"
    r"|non[\s-]+"
    r")$"
)
_NEGATION_LOOKBACK_CHARS = 36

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
    re.compile(
        r"(?i)\bpermanent\s+(?:[a-z0-9+/.-]+\s+){0,3}"
        r"(?:employee|role|position|staff|hire|opportunity|placement|contract|job|"
        r"opening|vacancy|developer|engineer|programmer|architect|analyst|designer|"
        r"consultant|specialist|manager|lead|admin|administrator|devops|qa|tester)\b"
    ),
    re.compile(r"(?i)\bpermanent\s+(?:employment|full[\s-]?time|part[\s-]?time|w-?2)\b"),
    re.compile(r"(?i)\bW-?2\s+(?:only|employee|full[\s-]?time|role|position)\b"),
    re.compile(r"(?i)\bFTE\b"),
    re.compile(r"(?i)\b(?:employee|staff)\s+position\b"),
    re.compile(r"(?i)\bpart[\s-]?time\s+(?:employee|staff)\b"),
)

_EMPLOYMENT_SIGNALS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\b(?:annual|base|competitive)\s+salary\b"),
    re.compile(r"(?i)\bsalary\s+(?:range|package|of\s+\$|\:\s*\$)\b"),
    re.compile(r"(?i)\bemployee\s+benefits\b"),
    re.compile(r"(?i)\b401\s*\(?k\)?\b"),
    re.compile(r"(?i)\bhealth\s+insurance\b"),
    re.compile(r"(?i)\bpaid\s+time\s+off\b"),
    re.compile(r"(?i)\b40\s*(?:hours?\s*(?:per|/)\s*week|hrs?\s*(?:per|/)\s*week|h\s*/\s*week)\b"),
    re.compile(r"(?i)\b(?:monthly|regular|bi-?weekly)\s+payroll\b"),
    re.compile(r"(?i)\blong[\s-]?term\s+(?:career\s+progression|employment|employee|staff)\b"),
    re.compile(r"(?i)\bcareer\s+progression\b"),
    re.compile(r"(?i)\bongoing\s+(?:daily\s+)?responsibilities\b"),
    re.compile(r"(?i)\b(?:employee\s+equity|stock\s+options)\b"),
)

_SALARY_SIGNAL_RE = re.compile(r"(?i)\bsalary\b")
_BENEFITS_SIGNAL_RE = re.compile(
    r"(?i)\b(?:benefits|pto|paid\s+vacation|paid\s+leave|dental|vision|401\s*\(?k\)?|insurance|equity|bonus)\b"
)
_JOIN_TEAM_RE = re.compile(r"(?i)\bjoin\s+our\s+(?:engineering\s+|core\s+|product\s+|development\s+)?team\b")
_ONGOING_DUTY_RE = re.compile(
    r"(?i)\b(?:ongoing|daily\s+responsibilities|core\s+hours|long[\s-]?term\s+role|"
    r"regular\s+hours|weekly\s+hours|40\s*h|salary|benefits|pto|payroll)\b"
)

_CONTRACT_TO_HIRE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\bcontract[\s-]+to[\s-]+hire\b"),
    re.compile(r"(?i)\btemp[\s-]+to[\s-]+perm\b"),
    re.compile(r"(?i)\bcontract[\s-]+to[\s-]+perm(?:anent)?\b"),
    re.compile(r"(?i)\bconvert\s+(?:into|to)\s+(?:a\s+)?(?:permanent|full[\s-]?time)\b"),
    re.compile(r"(?i)\bpath\s+to\s+(?:permanent|full[\s-]?time)\b"),
)

_ONSITE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\bon[\s-]?site\b"),
    re.compile(r"(?i)\bonsite\b"),
    re.compile(r"(?i)\bin[\s-]?office(?:\s+attendance)?\b"),
    re.compile(r"(?i)\bmust\s+(?:work|be|attend)\s+(?:in|from)\s+(?:the\s+)?office\b"),
    re.compile(r"(?i)\bmust\s+attend\s+in[\s-]?person\b"),
    re.compile(r"(?i)\bin[\s-]?person\s+attendance\b"),
    re.compile(
        r"(?i)\b\d+\s*(?:days?|d)\s*(?:/|per)\s*(?:week|wk)\s+in\s+(?:(?:the|our)\s+)?(?:[A-Za-z0-9.-]+\s+){0,3}office\b"
    ),
    re.compile(r"(?i)\b\d+\s*(?:days?|d)\s*(?:/|per)\s*(?:week|wk)\s+on[\s-]?site\b"),
    re.compile(r"(?i)\b\d+\s*(?:days?|d)\s+(?:a|per)\s+week\s+(?:in\s+(?:the\s+)?office|on[\s-]?site)\b"),
)

_HYBRID_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)\bhybrid[\s/-]+(?:work(?:ing)?|schedule|role|position|model|remote|"
        r"arrangement|environment|office|onsite|on-?site|in-?office|setting|setup|policy)\b"
    ),
    re.compile(
        r"(?i)\b(?:work(?:ing)?\s+(?:mode|model|arrangement|schedule|style|location)|"
        r"location(?:\s+type)?)\s*[:\-]\s*hybrid\b"
    ),
    re.compile(r"(?i)\b(?:remote|on-?site|in-?office)\s*/\s*hybrid\b"),
    re.compile(r"(?i)\bhybrid\s*\([^)]{0,40}(?:office|on-?site|days?|remote)[^)]*\)"),
)
_LOCATION_STANDALONE_HYBRID_RE = re.compile(r"(?i)^\s*hybrid(?:\s*(?:$|[-–—,(/]))")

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

_REMOTE_ONLY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\b100%\s+remote\b"),
    re.compile(r"(?i)\bfully\s+remote\b"),
    re.compile(r"(?i)\bremote[\s-]+only\b"),
    re.compile(r"(?i)\bwork\s+from\s+anywhere\b"),
)

_REMOTE_PATTERNS: tuple[re.Pattern[str], ...] = (
    *_REMOTE_ONLY_PATTERNS,
    re.compile(r"(?i)\bremote\b"),
)

_FREELANCE_EVIDENCE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\bfreelance(?:r)?\b"),
    re.compile(r"(?i)\bfixed[\s-]?price\b"),
    re.compile(r"(?i)\bone[\s-]?off\b|\bone[\s-]?time\b"),
    re.compile(r"(?i)\bdeliverables?\b"),
    re.compile(r"(?i)\b(?:RFP|RFQ|statement\s+of\s+work|SOW)\b"),
    re.compile(r"(?i)\bmilestones?\b"),
    re.compile(r"(?i)\bshort[\s-]?term\s+(?:contract|project|engagement)\b"),
    re.compile(r"(?i)\bproject[\s-]based\b"),
)

_PHASED_SHORT_TERM_RE = re.compile(
    r"(?i)\b(?:phase\s*1|initial\s+(?:milestone|phase|mvp)|short[\s-]?term\s+phase)\b"
)

_DURATION_DAYS_RE = re.compile(
    r"(?i)\b(\d{1,3})(?:\s*(?:-|–|to)\s*(\d{1,3}))?\s*[-]?\s*days?\b(?!\s*(?:a|per|/)\s*week|\s*ago)"
)
_DURATION_WEEKS_RE = re.compile(
    r"(?i)\b(\d{1,2})(?:\s*(?:-|–|to)\s*(\d{1,2}))?\s*[-]?\s*weeks?\b(?!\s*(?:ago|old))"
)
_DURATION_MONTHS_RE = re.compile(
    r"(?i)\b(\d{1,2})(?:\s*(?:-|–|to)\s*(\d{1,2}))?\s*[-]?\s*months?\b(?!\s*(?:ago|old))"
)
_DURATION_YEARS_RE = re.compile(
    r"(?i)\b(?:contract|project|duration|term|engagement)\s+(?:of\s+)?(\d{1,2})\+?\s*years?\b"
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


@dataclass(slots=True)
class V2TaxonomyClassification:
    """Deterministic v2 independent classification dimensions and eligibility gate output."""

    engagement_model: EngagementModel
    employment_term: EmploymentTerm
    delivery_mode: DeliveryMode
    scope_type: ScopeType
    duration_bucket: DurationBucket
    eligibility_status: EligibilityStatus
    eligibility_reason_codes: list[str]
    classification_confidence: Decimal
    classification_reason: str
    duration_min_days: int | None = None
    duration_max_days: int | None = None
    freelance_quote: str | None = None
    duration_quote: str | None = None


def _extract_non_negated_match(
    text: str,
    patterns: tuple[re.Pattern[str], ...],
) -> str | None:
    if not text:
        return None
    for pattern in patterns:
        for match in pattern.finditer(text):
            prefix = text[max(0, match.start() - _NEGATION_LOOKBACK_CHARS) : match.start()]
            if _NEGATION_PREFIX_RE.search(prefix):
                continue
            return match.group(0)
    return None


def detect_contract_to_hire(text: str) -> str | None:
    """Detect non-negated contract-to-hire / temp-to-perm conversion signals."""
    return _extract_non_negated_match(text, _CONTRACT_TO_HIRE_PATTERNS)


_BOUNDED_DURATION_WORK_RE = re.compile(
    r"(?i)\b(\d{1,3})(?:\s*(?:-|–|to)\s*(\d{1,3}))?\s*[-]?\s*(days?|weeks?)\s+"
    r"(?:contract|project|task|engagement|sprint|assignment)\b"
)


def has_freelance_evidence(text: str) -> str | None:
    """Return explicit freelance/fixed-price/one-off/deliverable evidence quote if present."""
    if not text:
        return None
    match = _extract_non_negated_match(text, _FREELANCE_EVIDENCE_PATTERNS)
    if match is not None:
        return match
    # Bounded 1-5 days / <=56 days or 1-8 weeks explicitly tied to a project/task/contract
    for dur_match in _BOUNDED_DURATION_WORK_RE.finditer(text):
        prefix = text[max(0, dur_match.start() - _NEGATION_LOOKBACK_CHARS) : dur_match.start()]
        if _NEGATION_PREFIX_RE.search(prefix):
            continue
        n1 = int(dur_match.group(1))
        n2 = int(dur_match.group(2)) if dur_match.group(2) else n1
        lower, upper = min(n1, n2), max(n1, n2)
        if lower < 1:
            continue
        unit = dur_match.group(3).lower()
        if (unit.startswith("day") and upper <= 56) or (
            unit.startswith("week") and upper <= 8
        ):
            return dur_match.group(0)
    return None


def detect_employment_signal(text: str) -> tuple[str, str] | None:
    """Detect employee-vacancy compensation, ongoing hours, or team-staff signals.

    Returns ``(rule_code, quoted_text)`` when matched, else ``None``.
    """
    if not text:
        return None

    ft_match = _extract_non_negated_match(text, _FULL_TIME_PATTERNS)
    if ft_match is not None:
        return "FULL_TIME_ROLE", ft_match

    emp_match = _extract_non_negated_match(text, _EMPLOYMENT_SIGNALS)
    if emp_match is not None:
        return "EMPLOYMENT_SIGNAL", emp_match

    salary_match = _extract_non_negated_match(text, (_SALARY_SIGNAL_RE,))
    benefits_match = _extract_non_negated_match(text, (_BENEFITS_SIGNAL_RE,))
    if salary_match is not None and benefits_match is not None:
        return "EMPLOYMENT_SIGNAL", f"{salary_match} + {benefits_match}"

    freelance_quote = has_freelance_evidence(text)
    join_match = _extract_non_negated_match(text, (_JOIN_TEAM_RE,))
    if join_match is not None:
        ongoing_match = _extract_non_negated_match(text, (_ONGOING_DUTY_RE,))
        if freelance_quote is None or ongoing_match is not None:
            return "EMPLOYMENT_SIGNAL", join_match

    if re.search(r"(?i)\bpart[\s-]?time\b", text) and freelance_quote is None:
        ongoing_match = _extract_non_negated_match(text, (_ONGOING_DUTY_RE,))
        if ongoing_match is not None:
            return "EMPLOYMENT_SIGNAL", f"part-time + {ongoing_match}"
        if re.search(r"(?i)\b(?:employee|staff|team\s+member|payroll)\b", text):
            return "EMPLOYMENT_SIGNAL", "part-time employee"

    return None


def classify_duration_bucket(
    *,
    title: str,
    description: str,
    duration_min_days: int | None = None,
    duration_max_days: int | None = None,
) -> tuple[DurationBucket, int | None, int | None, str | None]:
    """Deterministically map explicit duration bounds or regex phrases to DurationBucket."""
    if duration_min_days is not None or duration_max_days is not None:
        ref_days = duration_max_days if duration_max_days is not None else duration_min_days
        assert ref_days is not None
        if ref_days <= 5:
            return DurationBucket.MICRO_1_5_DAYS, duration_min_days, duration_max_days, None
        if ref_days <= 56:
            return DurationBucket.SHORT_1_8_WEEKS, duration_min_days, duration_max_days, None
        return DurationBucket.OVER_8_WEEKS, duration_min_days, duration_max_days, None

    combined = f"{title}\n{description}"
    if not combined.strip():
        return DurationBucket.UNKNOWN, None, None, None

    years_m = _DURATION_YEARS_RE.search(combined)
    if years_m:
        yrs = int(years_m.group(1))
        days = yrs * 365
        return DurationBucket.OVER_8_WEEKS, days, days, years_m.group(0)

    months_m = _DURATION_MONTHS_RE.search(combined)
    if months_m:
        m1 = int(months_m.group(1))
        m2 = int(months_m.group(2)) if months_m.group(2) else m1
        min_d, max_d = min(m1, m2) * 30, max(m1, m2) * 30
        bucket = (
            DurationBucket.SHORT_1_8_WEEKS
            if max_d <= 56
            else DurationBucket.OVER_8_WEEKS
        )
        return bucket, min_d, max_d, months_m.group(0)

    weeks_m = _DURATION_WEEKS_RE.search(combined)
    if weeks_m:
        w1 = int(weeks_m.group(1))
        w2 = int(weeks_m.group(2)) if weeks_m.group(2) else w1
        min_d, max_d = min(w1, w2) * 7, max(w1, w2) * 7
        bucket = (
            DurationBucket.SHORT_1_8_WEEKS
            if max_d <= 56
            else DurationBucket.OVER_8_WEEKS
        )
        return bucket, min_d, max_d, weeks_m.group(0)

    days_m = _DURATION_DAYS_RE.search(combined)
    if days_m:
        d1 = int(days_m.group(1))
        d2 = int(days_m.group(2)) if days_m.group(2) else d1
        min_d, max_d = min(d1, d2), max(d1, d2)
        if max_d <= 5:
            bucket = DurationBucket.MICRO_1_5_DAYS
        elif max_d <= 56:
            bucket = DurationBucket.SHORT_1_8_WEEKS
        else:
            bucket = DurationBucket.OVER_8_WEEKS
        return bucket, min_d, max_d, days_m.group(0)

    return DurationBucket.UNKNOWN, None, None, None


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
        prefix = combined[max(0, region_match.start() - _NEGATION_LOOKBACK_CHARS) : region_match.start()]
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
    duration_min_days: int | None = None,
    duration_max_days: int | None = None,
    duration_bucket: DurationBucket | None = None,
    engagement_model: EngagementModel | None = None,
    delivery_mode: DeliveryMode | None = None,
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

    if engagement_type == EngagementType.FULL_TIME or engagement_model == EngagementModel.EMPLOYEE:
        findings.append(
            RuleFinding(
                rule_code="FULL_TIME_ROLE",
                evidence_type="contract_type",
                field_name="engagement_type" if engagement_type == EngagementType.FULL_TIME else "engagement_model",
                quoted_text=(
                    EngagementType.FULL_TIME.value
                    if engagement_type == EngagementType.FULL_TIME
                    else EngagementModel.EMPLOYEE.value
                ),
            )
        )
    else:
        emp_sig = detect_employment_signal(combined)
        if emp_sig is not None:
            rule_code, quote = emp_sig
            findings.append(
                RuleFinding(
                    rule_code=rule_code,
                    evidence_type="contract_type",
                    field_name="description",
                    quoted_text=quote,
                )
            )

    c2h_match = detect_contract_to_hire(combined)
    if c2h_match is not None:
        findings.append(
            RuleFinding(
                rule_code="CONTRACT_TO_HIRE",
                evidence_type="contract_type",
                field_name="description",
                quoted_text=c2h_match,
            )
        )

    onsite_text_match = _extract_non_negated_match(combined, _ONSITE_PATTERNS)
    if remote_status == RemoteStatus.ONSITE or delivery_mode == DeliveryMode.ONSITE:
        findings.append(
            RuleFinding(
                rule_code="ONSITE_REQUIRED",
                evidence_type="remote_requirement",
                field_name="remote_status" if remote_status == RemoteStatus.ONSITE else "delivery_mode",
                quoted_text=onsite_text_match or RemoteStatus.ONSITE.value,
            )
        )
    elif onsite_text_match is not None:
        findings.append(
            RuleFinding(
                rule_code="ONSITE_REQUIRED",
                evidence_type="remote_requirement",
                field_name="description",
                quoted_text=onsite_text_match,
            )
        )

    hybrid_text_match = _extract_non_negated_match(combined, _HYBRID_PATTERNS)
    if hybrid_text_match is None and location_text and _LOCATION_STANDALONE_HYBRID_RE.match(location_text):
        hybrid_text_match = location_text.strip()
    is_hybrid = (
        remote_status == RemoteStatus.HYBRID
        or delivery_mode == DeliveryMode.HYBRID
        or hybrid_text_match is not None
    )
    if is_hybrid:
        has_remote_only_confirm = _extract_non_negated_match(combined, _REMOTE_ONLY_PATTERNS) is not None
        if onsite_text_match is not None or not has_remote_only_confirm:
            findings.append(
                RuleFinding(
                    rule_code="HYBRID_REQUIRED",
                    evidence_type="remote_requirement",
                    field_name="description" if hybrid_text_match else "remote_status",
                    quoted_text=hybrid_text_match or onsite_text_match or RemoteStatus.HYBRID.value,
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

    resolved_bucket = duration_bucket
    dur_quote: str | None = None
    if resolved_bucket in (None, DurationBucket.UNKNOWN):
        resolved_bucket, _, _, dur_quote = classify_duration_bucket(
            title=title,
            description=description,
            duration_min_days=duration_min_days,
            duration_max_days=duration_max_days,
        )
    if resolved_bucket == DurationBucket.OVER_8_WEEKS and not _PHASED_SHORT_TERM_RE.search(combined):
        findings.append(
            RuleFinding(
                rule_code="DURATION_OVER_8_WEEKS",
                evidence_type="contract_type",
                field_name="duration_bucket",
                quoted_text=dur_quote or DurationBucket.OVER_8_WEEKS.value,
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
    """Infer explicit REMOTE / HYBRID / ONSITE status with quote span; keep UNKNOWN if absent."""
    if current_status == RemoteStatus.ONSITE:
        return RemoteStatus.ONSITE, RemoteStatus.ONSITE.value

    combined = f"{title}\n{description}\n{location_text or ''}"
    hybrid_match = _extract_non_negated_match(combined, _HYBRID_PATTERNS)
    if hybrid_match is None and location_text and _LOCATION_STANDALONE_HYBRID_RE.match(location_text):
        hybrid_match = location_text.strip()
    if hybrid_match is not None:
        return RemoteStatus.HYBRID, hybrid_match

    # Preserve existing HYBRID rather than overwriting it with REMOTE when "remote" also appears.
    if current_status == RemoteStatus.HYBRID:
        return RemoteStatus.HYBRID, RemoteStatus.HYBRID.value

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
    """Detect legacy EngagementType signal for compatibility; never classify employment/c2h as freelance."""
    if current_type == EngagementType.FULL_TIME:
        return EngagementType.FULL_TIME, EngagementType.FULL_TIME.value

    combined = f"{title}\n{description}"
    emp_sig = detect_employment_signal(combined)
    if emp_sig is not None:
        return EngagementType.FULL_TIME, emp_sig[1]

    c2h_match = detect_contract_to_hire(combined)
    if c2h_match is not None:
        return EngagementType.FULL_TIME, c2h_match

    for eng_type, pattern in _ENGAGEMENT_PATTERNS:
        match = pattern.search(combined)
        if match:
            prefix = combined[max(0, match.start() - _NEGATION_LOOKBACK_CHARS) : match.start()]
            if _NEGATION_PREFIX_RE.search(prefix):
                continue
            return eng_type, match.group(0)

    if current_type != EngagementType.UNKNOWN:
        return current_type, None
    return EngagementType.UNKNOWN, None


def classify_v2_dimensions(
    *,
    title: str,
    description: str,
    remote_status: RemoteStatus,
    engagement_type: EngagementType,
    duration_min_days: int | None = None,
    duration_max_days: int | None = None,
    hard_findings: list[RuleFinding] | None = None,
) -> V2TaxonomyClassification:
    """Compute independent v2 taxonomy dimensions without collapsing delivery into engagement."""
    combined = f"{title}\n{description}"

    # 1. Delivery mode mirrors location/attendance only (never infers freelance).
    delivery_map = {
        RemoteStatus.REMOTE: DeliveryMode.REMOTE,
        RemoteStatus.ONSITE: DeliveryMode.ONSITE,
        RemoteStatus.HYBRID: DeliveryMode.HYBRID,
        RemoteStatus.UNKNOWN: DeliveryMode.UNKNOWN,
    }
    delivery_mode = delivery_map.get(remote_status, DeliveryMode.UNKNOWN)

    # 2. Duration bucket
    dur_bucket, parsed_min_d, parsed_max_d, dur_quote = classify_duration_bucket(
        title=title,
        description=description,
        duration_min_days=duration_min_days,
        duration_max_days=duration_max_days,
    )

    # 3. Engagement model, employment term, and scope type (independent of delivery_mode)
    emp_sig = detect_employment_signal(combined)
    c2h_match = detect_contract_to_hire(combined)
    freelance_quote = has_freelance_evidence(combined)

    if engagement_type == EngagementType.FULL_TIME or emp_sig is not None or c2h_match is not None:
        engagement_model = EngagementModel.EMPLOYEE
        if re.search(r"(?i)\b(?:permanent|full[\s-]?time|w-?2|fte|convert)\b", combined):
            employment_term = EmploymentTerm.PERMANENT
        else:
            employment_term = EmploymentTerm.ONGOING
        scope_type = ScopeType.ONGOING_RESPONSIBILITIES
    elif freelance_quote is not None:
        if re.search(r"(?i)\bcontract(?:or|ing)?\b", combined) and not re.search(
            r"(?i)\b(?:fixed[\s-]?price|one[\s-]?off|one[\s-]?time|project[\s-]based|rfp|rfq)\b",
            combined,
        ):
            engagement_model = EngagementModel.FREELANCE_CONTRACT
        else:
            engagement_model = EngagementModel.FREELANCE_PROJECT

        if re.search(r"(?i)\b(?:one[\s-]?off|one[\s-]?time)\b", combined) or (
            dur_bucket == DurationBucket.MICRO_1_5_DAYS
        ):
            employment_term = EmploymentTerm.ONE_OFF
        elif dur_bucket == DurationBucket.SHORT_1_8_WEEKS or re.search(
            r"(?i)\bshort[\s-]?term\b", combined
        ):
            employment_term = EmploymentTerm.SHORT_TERM
        else:
            employment_term = EmploymentTerm.UNKNOWN

        if re.search(
            r"(?i)\b(?:deliverables?|fixed[\s-]?price|one[\s-]?off|one[\s-]?time|"
            r"milestones?|rfp|rfq|sow|statement\s+of\s+work)\b",
            combined,
        ):
            scope_type = ScopeType.DEFINED_DELIVERABLES
        elif re.search(r"(?i)\bongoing\b", combined):
            scope_type = ScopeType.MIXED
        else:
            scope_type = ScopeType.DEFINED_DELIVERABLES if dur_bucket in {
                DurationBucket.MICRO_1_5_DAYS,
                DurationBucket.SHORT_1_8_WEEKS,
            } else ScopeType.UNKNOWN
    else:
        # Bare "contract" or "part-time" without freelance/bounded-scope evidence stays UNKNOWN.
        engagement_model = EngagementModel.UNKNOWN
        employment_term = EmploymentTerm.UNKNOWN
        scope_type = (
            ScopeType.ONGOING_RESPONSIBILITIES
            if re.search(r"(?i)\bongoing\b", combined)
            else ScopeType.UNKNOWN
        )

    # 4. Eligibility status & reason codes
    findings_list = hard_findings or []
    if findings_list:
        eligibility_status = EligibilityStatus.REJECT
        reason_codes = list(dict.fromkeys(f.rule_code for f in findings_list))
        confidence = Decimal("0.920")
        reason = f"Rejected by deterministic rules: {', '.join(reason_codes)}."
    else:
        review_codes: list[str] = []
        if engagement_model == EngagementModel.UNKNOWN:
            review_codes.append("UNKNOWN_ENGAGEMENT_MODEL")
        if dur_bucket == DurationBucket.UNKNOWN:
            review_codes.append("UNKNOWN_DURATION")
        if scope_type in {ScopeType.UNKNOWN, ScopeType.MIXED}:
            review_codes.append("UNCLEAR_SCOPE_TYPE")
        if delivery_mode == DeliveryMode.UNKNOWN:
            review_codes.append("UNKNOWN_DELIVERY_MODE")

        if review_codes:
            eligibility_status = EligibilityStatus.REVIEW
            reason_codes = review_codes
            confidence = Decimal("0.550")
            reason = f"Requires review due to incomplete/ambiguous evidence: {', '.join(review_codes)}."
        else:
            eligibility_status = EligibilityStatus.ELIGIBLE
            reason_codes = ["FREELANCE_ELIGIBLE"]
            confidence = Decimal("0.880")
            reason = (
                f"Eligible {engagement_model.value} ({dur_bucket.value}, {delivery_mode.value}, "
                f"{scope_type.value})."
            )

    return V2TaxonomyClassification(
        engagement_model=engagement_model,
        employment_term=employment_term,
        delivery_mode=delivery_mode,
        scope_type=scope_type,
        duration_bucket=dur_bucket,
        eligibility_status=eligibility_status,
        eligibility_reason_codes=reason_codes,
        classification_confidence=confidence,
        classification_reason=reason,
        duration_min_days=parsed_min_d,
        duration_max_days=parsed_max_d,
        freelance_quote=freelance_quote,
        duration_quote=dur_quote,
    )
