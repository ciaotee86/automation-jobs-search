"""Deterministic field normalizers for whitespace, dates, currencies, countries, and canonical URLs."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, Field

from backend.db.models.enums import BudgetStatus
from backend.integrations.source_adapters.base import AdapterItemDTO

_TRACKING_PARAM_EXACT = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "ref",
        "ref_src",
        "referrer",
        "source",
        "trk",
        "trkinfo",
        "yclid",
        "_ga",
        "_gl",
        "igshid",
        "si",
    }
)

_CURRENCY_ALIASES: dict[str, str] = {
    "$": "USD",
    "US$": "USD",
    "USD": "USD",
    "US DOLLAR": "USD",
    "US DOLLARS": "USD",
    "€": "EUR",
    "EUR": "EUR",
    "EURO": "EUR",
    "EUROS": "EUR",
    "£": "GBP",
    "GBP": "GBP",
    "POUND": "GBP",
    "POUNDS": "GBP",
    "C$": "CAD",
    "CA$": "CAD",
    "CAD": "CAD",
    "A$": "AUD",
    "AU$": "AUD",
    "AUD": "AUD",
    "₫": "VND",
    "VND": "VND",
    "SGD": "SGD",
    "S$": "SGD",
    "CHF": "CHF",
    "PLN": "PLN",
    "SEK": "SEK",
    "NOK": "NOK",
    "DKK": "DKK",
    "JPY": "JPY",
    "¥": "JPY",
    "INR": "INR",
    "₹": "INR",
    "AED": "AED",
    "SAR": "SAR",
}

_COUNTRY_ALIASES: dict[str, str] = {
    # Primary target markets
    "us": "US",
    "usa": "US",
    "u.s.": "US",
    "u.s.a.": "US",
    "united states": "US",
    "united states of america": "US",
    "ca": "CA",
    "can": "CA",
    "canada": "CA",
    "au": "AU",
    "aus": "AU",
    "australia": "AU",
    "vn": "VN",
    "vnm": "VN",
    "vietnam": "VN",
    "viet nam": "VN",
    "việt nam": "VN",
    # Europe
    "eu": "EU",
    "europe": "EU",
    "european union": "EU",
    "uk": "GB",
    "gb": "GB",
    "gbr": "GB",
    "united kingdom": "GB",
    "great britain": "GB",
    "england": "GB",
    "scotland": "GB",
    "wales": "GB",
    "de": "DE",
    "deu": "DE",
    "germany": "DE",
    "deutschland": "DE",
    "fr": "FR",
    "fra": "FR",
    "france": "FR",
    "nl": "NL",
    "nld": "NL",
    "netherlands": "NL",
    "the netherlands": "NL",
    "holland": "NL",
    "es": "ES",
    "esp": "ES",
    "spain": "ES",
    "españa": "ES",
    "it": "IT",
    "ita": "IT",
    "italy": "IT",
    "italia": "IT",
    "pt": "PT",
    "prt": "PT",
    "portugal": "PT",
    "ie": "IE",
    "irl": "IE",
    "ireland": "IE",
    "pl": "PL",
    "pol": "PL",
    "poland": "PL",
    "se": "SE",
    "swe": "SE",
    "sweden": "SE",
    "no": "NO",
    "nor": "NO",
    "norway": "NO",
    "dk": "DK",
    "dnk": "DK",
    "denmark": "DK",
    "fi": "FI",
    "fin": "FI",
    "finland": "FI",
    "ch": "CH",
    "che": "CH",
    "switzerland": "CH",
    "at": "AT",
    "aut": "AT",
    "austria": "AT",
    "be": "BE",
    "bel": "BE",
    "belgium": "BE",
    "cz": "CZ",
    "cze": "CZ",
    "czechia": "CZ",
    "czech republic": "CZ",
    "ro": "RO",
    "rou": "RO",
    "romania": "RO",
    "hu": "HU",
    "hun": "HU",
    "hungary": "HU",
    "gr": "GR",
    "grc": "GR",
    "greece": "GR",
    "ee": "EE",
    "est": "EE",
    "estonia": "EE",
    "lv": "LV",
    "lva": "LV",
    "latvia": "LV",
    "lt": "LT",
    "ltu": "LT",
    "lithuania": "LT",
    "lu": "LU",
    "lux": "LU",
    "luxembourg": "LU",
    "bg": "BG",
    "bgr": "BG",
    "bulgaria": "BG",
    "hr": "HR",
    "hrv": "HR",
    "croatia": "HR",
    "sk": "SK",
    "svk": "SK",
    "slovakia": "SK",
    "si": "SI",
    "svn": "SI",
    "slovenia": "SI",
    "cy": "CY",
    "cyp": "CY",
    "cyprus": "CY",
    "mt": "MT",
    "mlt": "MT",
    "malta": "MT",
    "is": "IS",
    "isl": "IS",
    "iceland": "IS",
    "ua": "UA",
    "ukr": "UA",
    "ukraine": "UA",
    "rs": "RS",
    "srb": "RS",
    "serbia": "RS",
    # Excluded markets (explicit evidence only)
    "in": "IN",
    "ind": "IN",
    "india": "IN",
    "bharat": "IN",
    "jp": "JP",
    "jpn": "JP",
    "japan": "JP",
    "nippon": "JP",
    "ae": "AE",
    "are": "AE",
    "uae": "AE",
    "united arab emirates": "AE",
    "dubai": "AE",
    "abu dhabi": "AE",
    "sa": "SA",
    "sau": "SA",
    "ksa": "SA",
    "saudi arabia": "SA",
    "qa": "QA",
    "qat": "QA",
    "qatar": "QA",
    "kw": "KW",
    "kwt": "KW",
    "kuwait": "KW",
    "bh": "BH",
    "bhr": "BH",
    "bahrain": "BH",
    "om": "OM",
    "omn": "OM",
    "oman": "OM",
    "il": "IL",
    "isr": "IL",
    "israel": "IL",
    "jo": "JO",
    "jor": "JO",
    "jordan": "JO",
    "lb": "LB",
    "lbn": "LB",
    "lebanon": "LB",
    "iq": "IQ",
    "irq": "IQ",
    "iraq": "IQ",
    "ir": "IR",
    "irn": "IR",
    "iran": "IR",
    "tr": "TR",
    "tur": "TR",
    "turkey": "TR",
    "türkiye": "TR",
    "eg": "EG",
    "egy": "EG",
    "egypt": "EG",
    "ye": "YE",
    "yem": "YE",
    "yemen": "YE",
    "sy": "SY",
    "syr": "SY",
    "syria": "SY",
    "ps": "PS",
    "pse": "PS",
    "palestine": "PS",
    # Other non-target markets (explicit evidence only)
    "sg": "SG",
    "sgp": "SG",
    "singapore": "SG",
    "nz": "NZ",
    "nzl": "NZ",
    "new zealand": "NZ",
    "br": "BR",
    "bra": "BR",
    "brazil": "BR",
    "brasil": "BR",
    "mx": "MX",
    "mex": "MX",
    "mexico": "MX",
    "ar": "AR",
    "arg": "AR",
    "argentina": "AR",
    "cl": "CL",
    "chl": "CL",
    "chile": "CL",
    "co": "CO",
    "col": "CO",
    "colombia": "CO",
    "kr": "KR",
    "kor": "KR",
    "south korea": "KR",
    "tw": "TW",
    "twn": "TW",
    "taiwan": "TW",
    "hk": "HK",
    "hkg": "HK",
    "hong kong": "HK",
    "th": "TH",
    "tha": "TH",
    "thailand": "TH",
    "my": "MY",
    "mys": "MY",
    "malaysia": "MY",
    "id": "ID",
    "idn": "ID",
    "indonesia": "ID",
    "ph": "PH",
    "phl": "PH",
    "philippines": "PH",
    "cn": "CN",
    "chn": "CN",
    "china": "CN",
    "za": "ZA",
    "zaf": "ZA",
    "south africa": "ZA",
    "ng": "NG",
    "nga": "NG",
    "nigeria": "NG",
    "ke": "KE",
    "ken": "KE",
    "kenya": "KE",
}

_TWO_LETTER_CODES = frozenset(_COUNTRY_ALIASES.values()) | {
    "SG",
    "NZ",
    "BR",
    "MX",
    "AR",
    "CL",
    "CO",
    "KR",
    "TW",
    "HK",
    "TH",
    "MY",
    "ID",
    "PH",
    "CN",
    "ZA",
    "NG",
    "KE",
}


def normalize_whitespace(text: str | None) -> str:
    """Collapse all runs of whitespace into single spaces and strip ends."""
    if not text:
        return ""
    return " ".join(text.split())


def normalize_multiline_text(text: str | None) -> str:
    """Normalize line endings and horizontal spaces while keeping paragraph breaks."""
    if not text:
        return ""
    unified = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in unified.split("\n")]
    collapsed = re.sub(r"\n{3,}", "\n\n", "\n".join(lines))
    return collapsed.strip()


def normalize_iso_date(value: datetime | str | None) -> datetime | None:
    """Parse an ISO-8601 or RFC-2822 date/timestamp into a UTC-aware datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return (
            value.replace(tzinfo=timezone.utc)
            if value.tzinfo is None
            else value.astimezone(timezone.utc)
        )
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None

    iso_candidate = cleaned[:-1] + "+00:00" if cleaned.endswith(("Z", "z")) else cleaned
    try:
        parsed = datetime.fromisoformat(iso_candidate)
        return (
            parsed.replace(tzinfo=timezone.utc)
            if parsed.tzinfo is None
            else parsed.astimezone(timezone.utc)
        )
    except ValueError:
        pass

    try:
        parsed_rfc = parsedate_to_datetime(cleaned)
        return (
            parsed_rfc.replace(tzinfo=timezone.utc)
            if parsed_rfc.tzinfo is None
            else parsed_rfc.astimezone(timezone.utc)
        )
    except (TypeError, ValueError):
        return None


def normalize_currency_code(value: str | None) -> str | None:
    """Normalize currency symbols/names into uppercase 3-letter ISO-4217 code."""
    if not value or not isinstance(value, str):
        return None
    cleaned = normalize_whitespace(value).upper()
    if not cleaned:
        return None
    if cleaned in _CURRENCY_ALIASES:
        return _CURRENCY_ALIASES[cleaned]
    if re.fullmatch(r"[A-Z]{3}", cleaned):
        return cleaned
    return None


def normalize_country_code(value: str | None) -> str | None:
    """Normalize an explicit country string or location suffix into ISO-3166-1 alpha-2.

    Returns None when the location is missing, 'remote'/'worldwide', or ambiguous.
    Never infers country from language or personal/company names.
    """
    if not value or not isinstance(value, str):
        return None
    cleaned = normalize_whitespace(value)
    if not cleaned:
        return None

    lowered = cleaned.lower()
    if lowered in {"remote", "worldwide", "anywhere", "global", "unknown", "n/a", "na"}:
        return None

    if lowered in _COUNTRY_ALIASES:
        return _COUNTRY_ALIASES[lowered]

    if re.fullmatch(r"[A-Za-z]{2}", cleaned):
        upper = cleaned.upper()
        if upper in _TWO_LETTER_CODES:
            return upper
        return None

    # Check comma/pipe/paren separated tokens from right to left (e.g. "Austin, TX, USA").
    tokens = [tok.strip(" ()[]") for tok in re.split(r"[,/|()]+", cleaned) if tok.strip(" ()[]")]
    for token in reversed(tokens):
        tok_lower = token.lower()
        if tok_lower in _COUNTRY_ALIASES:
            return _COUNTRY_ALIASES[tok_lower]
        if re.fullmatch(r"[A-Z]{2}", token) and token in _TWO_LETTER_CODES:
            return token

    return None


def canonicalize_url(url: str) -> str:
    """Canonicalize an HTTP/HTTPS URL and strip tracking parameters (utm_*, fbclid, etc.)."""
    cleaned = url.strip()
    if not cleaned:
        return ""
    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or "").lower().rstrip(".")
    port = parsed.port

    netloc = hostname
    if ":" in hostname and not hostname.startswith("["):
        netloc = f"[{hostname}]"
    if port is not None:
        if not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
            netloc = f"{netloc}:{port}"

    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")

    kept_params: list[tuple[str, str]] = []
    for k, v in parse_qsl(parsed.query, keep_blank_values=False):
        k_lower = k.strip().lower()
        if k_lower.startswith("utm_") or k_lower in _TRACKING_PARAM_EXACT:
            continue
        kept_params.append((k, v))
    kept_params.sort(key=lambda pair: (pair[0].lower(), pair[1]))
    query = urlencode(kept_params, doseq=True)

    return urlunsplit((scheme, netloc, path, query, ""))


def _to_decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        dec = Decimal(str(value))
        return dec if dec >= 0 else None
    except (InvalidOperation, ValueError):
        return None


class NormalizedJobPayload(BaseModel):
    """Canonical normalized job representation ready for deduplication and pre-filtering."""

    source_id: uuid.UUID
    raw_record_id: uuid.UUID | None = None
    external_id: str | None = None
    source_url: str
    canonical_url: str
    title: str
    description: str
    location_text: str | None = None
    country_code: str | None = None
    budget_min: Decimal | None = None
    budget_max: Decimal | None = None
    budget_currency: str | None = None
    budget_status: BudgetStatus = BudgetStatus.UNKNOWN
    posted_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


def normalize_adapter_item(
    item: AdapterItemDTO,
    *,
    source_id: uuid.UUID,
    raw_record_id: uuid.UUID | None = None,
) -> NormalizedJobPayload:
    """Normalize an AdapterItemDTO into a NormalizedJobPayload without inventing missing facts."""
    norm_title = normalize_whitespace(item.title)
    norm_description = normalize_multiline_text(item.description)
    norm_location = normalize_whitespace(item.location_text) or None
    canon_url = canonicalize_url(item.source_url)

    meta = dict(item.metadata or {})
    explicit_country_raw = meta.get("country_code") or meta.get("country") or norm_location
    country_code = normalize_country_code(str(explicit_country_raw)) if explicit_country_raw else None

    budget_min = _to_decimal(meta.get("budget_min"))
    budget_max = _to_decimal(meta.get("budget_max"))
    if budget_min is not None and budget_max is not None and budget_max < budget_min:
        budget_min, budget_max = budget_max, budget_min

    currency_raw = meta.get("budget_currency") or meta.get("currency")
    budget_currency = normalize_currency_code(str(currency_raw)) if currency_raw else None
    budget_status = (
        BudgetStatus.KNOWN
        if (budget_min is not None or budget_max is not None)
        else BudgetStatus.UNKNOWN
    )

    posted_at = normalize_iso_date(item.published_at)

    return NormalizedJobPayload(
        source_id=source_id,
        raw_record_id=raw_record_id,
        external_id=item.source_key.strip() if item.source_key else None,
        source_url=item.source_url,
        canonical_url=canon_url or item.source_url,
        title=norm_title,
        description=norm_description,
        location_text=norm_location,
        country_code=country_code,
        budget_min=budget_min,
        budget_max=budget_max,
        budget_currency=budget_currency,
        budget_status=budget_status,
        posted_at=posted_at,
        metadata=meta,
    )
