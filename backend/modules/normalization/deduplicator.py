"""Stable deduplication fingerprinting and evidence-preserving job merging."""

from __future__ import annotations

import hashlib
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import ValidationFailedError
from backend.db.base import utc_now
from backend.db.models import Job, JobEvidence
from backend.db.models.enums import BudgetStatus, JobLifecycleStatus
from backend.modules.audit.service import record_audit_event
from backend.modules.normalization.normalizer import (
    NormalizedJobPayload,
    canonicalize_url,
    normalize_multiline_text,
    normalize_whitespace,
)


class FingerprintResult(BaseModel):
    """Stable deduplication fingerprint and strategy label."""

    fingerprint: str
    strategy: Literal["source_external_id", "canonical_url", "normalized_content"]


def compute_canonical_url_hash(url: str) -> str:
    canon = canonicalize_url(url)
    return hashlib.sha256(f"url:{canon}".encode("utf-8")).hexdigest()


def compute_normalized_content_hash(title: str, description: str) -> str:
    norm_title = normalize_whitespace(title).lower()
    norm_desc = normalize_multiline_text(description).lower()
    return hashlib.sha256(f"content:{norm_title}\n{norm_desc}".encode("utf-8")).hexdigest()


def compute_dedupe_fingerprint(
    *,
    source_id: uuid.UUID | str | None,
    external_id: str | None,
    canonical_url: str | None,
    normalized_title: str,
    normalized_description: str,
) -> FingerprintResult:
    """Compute a deterministic deduplication fingerprint.

    Priority:
    1. ``(source_id, external_id)``
    2. Canonical URL hash
    3. Normalized content hash (title + description; NEVER title alone)
    """
    ext = external_id.strip() if external_id and external_id.strip() else None
    if source_id is not None and ext is not None:
        digest = hashlib.sha256(f"src_ext:{source_id}:{ext}".encode("utf-8")).hexdigest()
        return FingerprintResult(fingerprint=f"src_ext:{digest}", strategy="source_external_id")

    canon = canonicalize_url(canonical_url or "")
    if canon:
        digest = hashlib.sha256(f"url:{canon}".encode("utf-8")).hexdigest()
        return FingerprintResult(fingerprint=f"url:{digest}", strategy="canonical_url")

    digest = compute_normalized_content_hash(normalized_title, normalized_description)
    return FingerprintResult(fingerprint=f"content:{digest}", strategy="normalized_content")


class DedupeUpsertResult(BaseModel):
    """Result returned by DeduplicationService.upsert_or_merge_job."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    job: Job
    created: bool
    merged: bool
    match_strategy: str | None = None
    fingerprint: str


class DeduplicationService:
    """Resolves duplicate jobs without false title-only merges and preserves evidence links."""

    @staticmethod
    async def _resolve_canonical_target(session: AsyncSession, job: Job) -> Job:
        current = job
        visited: set[uuid.UUID] = {current.id}
        while current.merged_into_job_id is not None:
            if current.merged_into_job_id in visited:
                break
            visited.add(current.merged_into_job_id)
            parent = await session.get(Job, current.merged_into_job_id)
            if parent is None:
                break
            current = parent
        return current

    @staticmethod
    async def find_duplicate_job(
        session: AsyncSession,
        normalized: NormalizedJobPayload,
        *,
        fingerprint: str,
    ) -> tuple[Job | None, str | None]:
        """Find an existing matching Job by external ID, fingerprint, URL, or full content.

        Never matches solely on title similarity.
        """
        # 1. Exact (source_id, external_id)
        if normalized.external_id:
            match = (
                await session.execute(
                    select(Job).where(
                        Job.primary_source_id == normalized.source_id,
                        Job.external_id == normalized.external_id,
                    )
                )
            ).scalar_one_or_none()
            if match is not None:
                return await DeduplicationService._resolve_canonical_target(session, match), "source_external_id"

        # 2. Exact dedupe_fingerprint
        match = (
            await session.execute(
                select(Job).where(Job.dedupe_fingerprint == fingerprint)
            )
        ).scalar_one_or_none()
        if match is not None:
            return await DeduplicationService._resolve_canonical_target(session, match), "dedupe_fingerprint"

        # 3. Cross-source exact canonical_url match
        if normalized.canonical_url:
            match = (
                await session.execute(
                    select(Job).where(
                        Job.canonical_url == normalized.canonical_url,
                        Job.merged_into_job_id.is_(None),
                    )
                )
            ).scalars().first()
            if match is not None:
                return match, "canonical_url"

        # 4. Exact normalized (title + description) content match — NEVER title alone
        norm_title = normalize_whitespace(normalized.title).lower()
        norm_desc = normalize_multiline_text(normalized.description).lower()
        if norm_title and len(norm_desc) >= 20:
            candidates = (
                await session.execute(
                    select(Job).where(
                        Job.merged_into_job_id.is_(None),
                        func.lower(Job.title) == norm_title,
                    )
                )
            ).scalars().all()
            for candidate in candidates:
                cand_title = normalize_whitespace(candidate.title).lower()
                cand_desc = normalize_multiline_text(candidate.description).lower()
                if cand_title == norm_title and cand_desc == norm_desc:
                    return candidate, "normalized_content"

        return None, None

    @staticmethod
    async def upsert_or_merge_job(
        session: AsyncSession,
        normalized: NormalizedJobPayload,
        *,
        actor_id: str = "deduplicator",
        correlation_id: str | None = None,
    ) -> DedupeUpsertResult:
        """Insert a new canonical Job or merge duplicate provenance/evidence into existing Job."""
        fp_result = compute_dedupe_fingerprint(
            source_id=normalized.source_id,
            external_id=normalized.external_id,
            canonical_url=normalized.canonical_url,
            normalized_title=normalized.title,
            normalized_description=normalized.description,
        )
        existing, strategy = await DeduplicationService.find_duplicate_job(
            session,
            normalized,
            fingerprint=fp_result.fingerprint,
        )

        now = utc_now()

        if existing is not None:
            before_snapshot = {
                "job_id": str(existing.id),
                "primary_source_id": str(existing.primary_source_id),
                "canonical_url": existing.canonical_url,
                "country_code": existing.country_code,
                "location_text": existing.location_text,
            }

            if existing.location_text is None and normalized.location_text is not None:
                existing.location_text = normalized.location_text
            if existing.country_code is None and normalized.country_code is not None:
                existing.country_code = normalized.country_code
            if existing.posted_at is None and normalized.posted_at is not None:
                existing.posted_at = normalized.posted_at
            if existing.budget_status == BudgetStatus.UNKNOWN and normalized.budget_status == BudgetStatus.KNOWN:
                existing.budget_min = normalized.budget_min
                existing.budget_max = normalized.budget_max
                existing.budget_currency = normalized.budget_currency
                existing.budget_status = BudgetStatus.KNOWN
            existing.last_verified_at = now

            if normalized.raw_record_id is not None:
                existing_ev = (
                    await session.execute(
                        select(JobEvidence.id).where(
                            JobEvidence.job_id == existing.id,
                            JobEvidence.raw_record_id == normalized.raw_record_id,
                        )
                    )
                ).scalar_one_or_none()
                if existing_ev is None:
                    evidence = JobEvidence(
                        job_id=existing.id,
                        raw_record_id=normalized.raw_record_id,
                        evidence_type="source_variant",
                        field_name="canonical_url",
                        quoted_text=normalized.title[:500],
                        source_url=normalized.source_url,
                        observed_at=now,
                    )
                    session.add(evidence)

            await session.flush()
            await session.refresh(existing)

            await record_audit_event(
                session,
                actor_type="SYSTEM",
                actor_id=actor_id,
                action="JOB_MERGED",
                entity_type="job",
                entity_id=str(existing.id),
                before_json=before_snapshot,
                after_json={
                    "job_id": str(existing.id),
                    "merged_from_source_id": str(normalized.source_id),
                    "merged_raw_record_id": str(normalized.raw_record_id) if normalized.raw_record_id else None,
                    "merged_canonical_url": normalized.canonical_url,
                    "match_strategy": strategy,
                },
                reason=f"Merged duplicate job record via {strategy}",
                correlation_id=correlation_id,
            )

            return DedupeUpsertResult(
                job=existing,
                created=False,
                merged=True,
                match_strategy=strategy,
                fingerprint=fp_result.fingerprint,
            )

        job = Job(
            primary_source_id=normalized.source_id,
            external_id=normalized.external_id,
            canonical_url=normalized.canonical_url,
            title=normalized.title,
            description=normalized.description,
            country_code=normalized.country_code,
            location_text=normalized.location_text,
            budget_min=normalized.budget_min,
            budget_max=normalized.budget_max,
            budget_currency=normalized.budget_currency,
            budget_status=normalized.budget_status,
            posted_at=normalized.posted_at,
            last_verified_at=now,
            lifecycle_status=JobLifecycleStatus.DISCOVERED,
            dedupe_fingerprint=fp_result.fingerprint,
        )
        session.add(job)
        await session.flush()

        if normalized.raw_record_id is not None:
            session.add(
                JobEvidence(
                    job_id=job.id,
                    raw_record_id=normalized.raw_record_id,
                    evidence_type="raw_capture",
                    field_name="source_url",
                    quoted_text=normalized.title[:500],
                    source_url=normalized.source_url,
                    observed_at=now,
                )
            )
            await session.flush()

        await session.refresh(job)
        return DedupeUpsertResult(
            job=job,
            created=True,
            merged=False,
            match_strategy=None,
            fingerprint=fp_result.fingerprint,
        )

    @staticmethod
    async def merge_jobs(
        session: AsyncSession,
        duplicate_job: Job,
        canonical_job: Job,
        *,
        actor_id: str = "deduplicator",
        reason: str = "Explicit duplicate job merge preserving evidence links",
        correlation_id: str | None = None,
    ) -> Job:
        """Merge an existing duplicate Job into canonical_job while preserving all JobEvidence links."""
        if duplicate_job.id == canonical_job.id:
            raise ValidationFailedError("Cannot merge a job into itself.")

        await session.execute(
            update(JobEvidence)
            .where(JobEvidence.job_id == duplicate_job.id)
            .values(job_id=canonical_job.id)
        )
        before_state = {
            "duplicate_job_id": str(duplicate_job.id),
            "duplicate_lifecycle_status": duplicate_job.lifecycle_status.value,
            "canonical_job_id": str(canonical_job.id),
        }
        duplicate_job.merged_into_job_id = canonical_job.id
        duplicate_job.lifecycle_status = JobLifecycleStatus.ARCHIVED
        await session.flush()
        await session.refresh(canonical_job)

        await record_audit_event(
            session,
            actor_type="SYSTEM",
            actor_id=actor_id,
            action="JOB_MERGED",
            entity_type="job",
            entity_id=str(canonical_job.id),
            before_json=before_state,
            after_json={
                "canonical_job_id": str(canonical_job.id),
                "merged_job_id": str(duplicate_job.id),
                "merged_lifecycle_status": JobLifecycleStatus.ARCHIVED.value,
            },
            reason=reason,
            correlation_id=correlation_id,
        )
        return canonical_job
