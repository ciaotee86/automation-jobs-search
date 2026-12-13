"""Evidence-backed email extraction and anti-guessing guard."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass

from backend.db.models.enums import PolicyStatus
from backend.db.models.job import JobEvidence
from backend.db.models.source import RawRecord, Source
from backend.modules.contacts.suppression import extract_email_domain, normalize_email

_EMAIL_EXTRACT_RE = re.compile(
    r"\b[A-Za-z0-9._%+-]{1,64}@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,63}\b"
)

_PERSONAL_EMAIL_DOMAINS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "yahoo.com",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "icloud.com",
        "me.com",
        "proton.me",
        "protonmail.com",
        "aol.com",
    }
)


@dataclass(slots=True)
class ExtractedEmailEvidence:
    """Verified email match tied directly to stored evidence or raw source payload."""

    email_address: str
    email_normalized: str
    contact_type: str
    evidence_url: str | None
    evidence_text: str | None
    backed: bool
    rejection_reason: str | None = None


def classify_contact_type(email: str) -> str:
    """Classify an email as personal webmail vs business/general domain contact."""
    domain = extract_email_domain(email)
    if domain in _PERSONAL_EMAIL_DOMAINS:
        return "personal"
    return "business"


def extract_emails_from_text(text: str) -> list[str]:
    """Extract unique email strings verbatim from text without guessing."""
    if not text:
        return []
    seen: set[str] = set()
    found: list[str] = []
    for match in _EMAIL_EXTRACT_RE.finditer(text):
        raw = match.group(0).strip()
        norm = normalize_email(raw)
        if norm and norm not in seen:
            seen.add(norm)
            found.append(raw)
    return found


def _raw_record_searchable_text(record: RawRecord) -> str:
    parts: list[str] = []
    if record.payload_text:
        parts.append(record.payload_text)
    if record.payload_json is not None:
        parts.append(json.dumps(record.payload_json, ensure_ascii=False, default=str))
    return "\n".join(parts)


def verify_email_is_evidence_backed(
    email: str,
    *,
    source: Source | None,
    evidences: Sequence[JobEvidence],
    raw_records: Sequence[RawRecord],
) -> ExtractedEmailEvidence:
    """Anti-guessing guard: require APPROVED source and verbatim presence in evidence/raw records."""
    raw_email = (email or "").strip()
    norm_email = normalize_email(raw_email)
    contact_type = classify_contact_type(norm_email)

    if source is None or source.policy_status != PolicyStatus.APPROVED:
        status_str = source.policy_status.value if source is not None else "MISSING"
        return ExtractedEmailEvidence(
            email_address=raw_email,
            email_normalized=norm_email,
            contact_type=contact_type,
            evidence_url=None,
            evidence_text=None,
            backed=False,
            rejection_reason=f"Source policy_status is {status_str}; expected APPROVED.",
        )

    if not norm_email:
        return ExtractedEmailEvidence(
            email_address=raw_email,
            email_normalized=norm_email,
            contact_type=contact_type,
            evidence_url=None,
            evidence_text=None,
            backed=False,
            rejection_reason="Empty email candidate.",
        )

    for ev in evidences:
        quoted = ev.quoted_text or ""
        if norm_email in quoted.lower():
            return ExtractedEmailEvidence(
                email_address=raw_email,
                email_normalized=norm_email,
                contact_type=contact_type,
                evidence_url=ev.source_url,
                evidence_text=quoted,
                backed=True,
            )

    for raw_rec in raw_records:
        searchable = _raw_record_searchable_text(raw_rec)
        if norm_email in searchable.lower():
            snippet_idx = searchable.lower().find(norm_email)
            start = max(0, snippet_idx - 80)
            end = min(len(searchable), snippet_idx + len(norm_email) + 80)
            return ExtractedEmailEvidence(
                email_address=raw_email,
                email_normalized=norm_email,
                contact_type=contact_type,
                evidence_url=raw_rec.source_url,
                evidence_text=searchable[start:end].strip(),
                backed=True,
            )

    return ExtractedEmailEvidence(
        email_address=raw_email,
        email_normalized=norm_email,
        contact_type=contact_type,
        evidence_url=None,
        evidence_text=None,
        backed=False,
        rejection_reason=(
            "Email address is not backed by stored JobEvidence or RawRecord text "
            "(guessed/inferred emails are prohibited)."
        ),
    )


def extract_evidence_backed_emails(
    *,
    source: Source | None,
    evidences: Sequence[JobEvidence],
    raw_records: Sequence[RawRecord],
) -> list[ExtractedEmailEvidence]:
    """Extract all unique emails backed by APPROVED source JobEvidence/RawRecords."""
    if source is None or source.policy_status != PolicyStatus.APPROVED:
        return []

    seen: set[str] = set()
    results: list[ExtractedEmailEvidence] = []

    for ev in evidences:
        for candidate in extract_emails_from_text(ev.quoted_text or ""):
            norm = normalize_email(candidate)
            if norm in seen:
                continue
            seen.add(norm)
            results.append(
                ExtractedEmailEvidence(
                    email_address=candidate,
                    email_normalized=norm,
                    contact_type=classify_contact_type(norm),
                    evidence_url=ev.source_url,
                    evidence_text=ev.quoted_text,
                    backed=True,
                )
            )

    for raw_rec in raw_records:
        searchable = _raw_record_searchable_text(raw_rec)
        for candidate in extract_emails_from_text(searchable):
            norm = normalize_email(candidate)
            if norm in seen:
                continue
            seen.add(norm)
            idx = searchable.lower().find(norm)
            start = max(0, idx - 80)
            end = min(len(searchable), idx + len(norm) + 80)
            results.append(
                ExtractedEmailEvidence(
                    email_address=candidate,
                    email_normalized=norm,
                    contact_type=classify_contact_type(norm),
                    evidence_url=raw_rec.source_url,
                    evidence_text=searchable[start:end].strip(),
                    backed=True,
                )
            )

    return results
