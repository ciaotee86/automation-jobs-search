"""Normalization, URL canonicalization, deduplication, and evidence-preserving merge module."""

from backend.modules.normalization.deduplicator import (
    DedupeUpsertResult,
    DeduplicationService,
    FingerprintResult,
    compute_canonical_url_hash,
    compute_dedupe_fingerprint,
    compute_normalized_content_hash,
)
from backend.modules.normalization.normalizer import (
    NormalizedJobPayload,
    canonicalize_url,
    normalize_adapter_item,
    normalize_country_code,
    normalize_currency_code,
    normalize_iso_date,
    normalize_multiline_text,
    normalize_whitespace,
)

__all__ = [
    "DedupeUpsertResult",
    "DeduplicationService",
    "FingerprintResult",
    "NormalizedJobPayload",
    "canonicalize_url",
    "compute_canonical_url_hash",
    "compute_dedupe_fingerprint",
    "compute_normalized_content_hash",
    "normalize_adapter_item",
    "normalize_country_code",
    "normalize_currency_code",
    "normalize_iso_date",
    "normalize_multiline_text",
    "normalize_whitespace",
]
