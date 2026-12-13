"""Phase 3 unit tests for RawStore immutability, deduplication, market/eligibility rules, and lifecycle."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings
from backend.core.errors import ConflictError
from backend.db.models import AuditEvent, Job, JobAnalysis, JobEvidence, RawRecord, Source
from backend.db.models.enums import (
    AccessMethod,
    BudgetStatus,
    EngagementType,
    JobLifecycleStatus,
    PolicyStatus,
    RemoteStatus,
    SourceHealthStatus,
    SourceType,
)
from backend.integrations.source_adapters.base import AdapterItemDTO
from backend.modules.discovery.raw_store import RawStore
from backend.modules.eligibility.evaluator import EligibilityEvaluator
from backend.modules.eligibility.lifecycle import transition_job_lifecycle
from backend.modules.normalization.deduplicator import DeduplicationService
from backend.modules.normalization.normalizer import (
    NormalizedJobPayload,
    canonicalize_url,
    normalize_adapter_item,
)


async def _create_approved_source(session: AsyncSession, name: str = "Test Source") -> Source:
    source = Source(
        name=name,
        source_type=SourceType.JOB_BOARD,
        base_url=f"https://board-{uuid.uuid4().hex[:8]}.example.org/jobs",
        access_method=AccessMethod.MANUAL_IMPORT,
        policy_status=PolicyStatus.APPROVED,
        policy_evidence_url="https://example.org/tos",
        policy_reviewed_by="operator",
        enabled=True,
        scan_interval_seconds=3600,
        health_status=SourceHealthStatus.HEALTHY,
    )
    session.add(source)
    await session.flush()
    return source


class TestRawStoreImmutabilityAndIdempotency:
    """Verify RawStore stores immutable raw records before AI and replays idempotently."""

    async def test_raw_store_persists_immutable_record_and_replays_idempotently(
        self,
        db_session: AsyncSession,
        test_settings: Settings,
    ) -> None:
        source = await _create_approved_source(db_session, "RawStore Board")
        store = RawStore(settings=test_settings)
        retrieved_at = datetime(2026, 12, 10, 8, 30, 0, tzinfo=timezone.utc)
        payload = {"id": "raw-100", "title": "Python API Contract", "budget": "$1500"}
        raw_text = "Need FastAPI engineer for 2-week contract."

        expected_canonical = (
            json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            + "\n"
            + raw_text
        )
        expected_hash = hashlib.sha256(expected_canonical.encode("utf-8")).hexdigest()

        first = await store.persist_raw_record(
            db_session,
            source_id=source.id,
            source_url="https://board.example.org/jobs/raw-100",
            external_id="raw-100",
            retrieved_at=retrieved_at,
            payload_json=payload,
            payload_text=raw_text,
            retention_days=30,
        )
        assert first.created is True
        assert first.record.content_hash == expected_hash
        assert first.record.retention_expires_at.replace(tzinfo=timezone.utc) == (
            retrieved_at + timedelta(days=30)
        )

        # Replay same external_id with altered payload -> must return original untouched record
        replay = await store.persist_raw_record(
            db_session,
            source_id=source.id,
            source_url="https://board.example.org/jobs/raw-100",
            external_id="raw-100",
            retrieved_at=retrieved_at + timedelta(hours=1),
            payload_json={"id": "raw-100", "title": "MUTATED TITLE"},
            payload_text="MUTATED TEXT",
        )
        assert replay.created is False
        assert replay.record.id == first.record.id
        assert replay.record.content_hash == expected_hash
        assert replay.record.payload_json == payload
        assert replay.record.payload_text == raw_text

        # Replay without external_id deduplicates by (source_id, content_hash)
        no_ext_1 = await store.persist_raw_record(
            db_session,
            source_id=source.id,
            source_url="https://board.example.org/jobs/anon-1",
            external_id=None,
            retrieved_at=retrieved_at,
            payload_json={"title": "Anon Task"},
            payload_text="Anon description",
        )
        no_ext_2 = await store.persist_raw_record(
            db_session,
            source_id=source.id,
            source_url="https://board.example.org/jobs/anon-1-dup",
            external_id=None,
            retrieved_at=retrieved_at,
            payload_json={"title": "Anon Task"},
            payload_text="Anon description",
        )
        assert no_ext_1.created is True
        assert no_ext_2.created is False
        assert no_ext_2.record.id == no_ext_1.record.id

        # Raw capture must happen before any AI analysis exists
        ai_count = (await db_session.execute(select(func.count()).select_from(JobAnalysis))).scalar_one()
        assert ai_count == 0


class TestNormalizationAndDeduplication:
    """Verify URL canonicalization and strict non-title-only deduplication."""

    async def test_deduplication_never_merges_distinct_jobs_with_identical_titles(
        self,
        db_session: AsyncSession,
    ) -> None:
        src_a = await _create_approved_source(db_session, "Board A")
        src_b = await _create_approved_source(db_session, "Board B")

        shared_title = "Senior Python Backend Engineer"
        job_a = NormalizedJobPayload(
            source_id=src_a.id,
            external_id="a-101",
            source_url="https://board-a.example.org/jobs/101",
            canonical_url="https://board-a.example.org/jobs/101",
            title=shared_title,
            description="Build FastAPI webhooks and PostgreSQL billing sync for Fintech client Alpha.",
            country_code="US",
        )
        job_b = NormalizedJobPayload(
            source_id=src_b.id,
            external_id="b-202",
            source_url="https://board-b.example.org/jobs/202",
            canonical_url="https://board-b.example.org/jobs/202",
            title=shared_title,
            description="Migrate legacy Django monolith to async microservices for Logistics client Beta.",
            country_code="CA",
        )

        res_a = await DeduplicationService.upsert_or_merge_job(db_session, job_a)
        res_b = await DeduplicationService.upsert_or_merge_job(db_session, job_b)

        assert res_a.created is True and res_a.merged is False
        assert res_b.created is True and res_b.merged is False
        assert res_a.job.id != res_b.job.id
        assert res_a.fingerprint != res_b.fingerprint

        total_jobs = (await db_session.execute(select(func.count()).select_from(Job))).scalar_one()
        assert total_jobs == 2

    async def test_cross_source_canonical_url_duplicate_merges_and_preserves_evidence(
        self,
        db_session: AsyncSession,
    ) -> None:
        src_a = await _create_approved_source(db_session, "Feed Primary")
        src_b = await _create_approved_source(db_session, "Feed Aggregator")

        raw_a = RawRecord(
            source_id=src_a.id,
            external_id="ext-1",
            source_url="https://company.example.org/jobs/42",
            content_hash="hash-a",
            payload_json={"id": "ext-1"},
        )
        raw_b = RawRecord(
            source_id=src_b.id,
            external_id="ext-2",
            source_url="https://company.example.org/jobs/42/?utm_source=agg&fbclid=xyz",
            content_hash="hash-b",
            payload_json={"id": "ext-2"},
        )
        db_session.add_all([raw_a, raw_b])
        await db_session.flush()

        dto_a = AdapterItemDTO(
            source_key="ext-1",
            source_url="https://company.example.org/jobs/42",
            retrieved_at=datetime.now(timezone.utc),
            title="Next.js Contract Fix",
            description="Short-term remote bugfix.",
        )
        dto_b = AdapterItemDTO(
            source_key="ext-2",
            source_url="https://company.example.org/jobs/42/?utm_source=agg&fbclid=xyz",
            retrieved_at=datetime.now(timezone.utc),
            title="Next.js Contract Fix",
            description="Short-term remote bugfix.",
            location_text="United States",
        )

        norm_a = normalize_adapter_item(dto_a, source_id=src_a.id, raw_record_id=raw_a.id)
        norm_b = normalize_adapter_item(dto_b, source_id=src_b.id, raw_record_id=raw_b.id)
        assert norm_a.canonical_url == "https://company.example.org/jobs/42"
        assert canonicalize_url(dto_b.source_url) == "https://company.example.org/jobs/42"

        first = await DeduplicationService.upsert_or_merge_job(db_session, norm_a)
        second = await DeduplicationService.upsert_or_merge_job(db_session, norm_b)

        assert first.created is True
        assert second.created is False
        assert second.merged is True
        assert second.match_strategy == "canonical_url"
        assert second.job.id == first.job.id
        assert second.job.country_code == "US"

        evidences = (
            await db_session.execute(
                select(JobEvidence).where(JobEvidence.job_id == first.job.id)
            )
        ).scalars().all()
        assert {ev.raw_record_id for ev in evidences} == {raw_a.id, raw_b.id}
        assert any(ev.evidence_type == "source_variant" for ev in evidences)


class TestExplicitEvidenceEligibilityFilter:
    """Verify market, remote, budget, and contract eligibility rules."""

    @pytest.mark.parametrize(
        ("country_code", "location_text"),
        [
            ("US", "Austin, TX, USA"),
            ("CA", "Toronto, Canada"),
            ("AU", "Sydney, Australia"),
            ("DE", "Berlin, Germany"),
            ("GB", "London, United Kingdom"),
            ("EU", "Europe"),
            ("VN", "Ho Chi Minh City, Vietnam"),
        ],
    )
    async def test_approved_markets_pass_prefilter(
        self,
        db_session: AsyncSession,
        country_code: str,
        location_text: str,
    ) -> None:
        source = await _create_approved_source(db_session)
        job = Job(
            primary_source_id=source.id,
            canonical_url=f"https://jobs.example.org/{uuid.uuid4()}",
            title="Remote Freelance API Developer",
            description="Short-term remote freelance engagement building REST APIs.",
            country_code=country_code,
            location_text=location_text,
            dedupe_fingerprint=f"fp-{uuid.uuid4()}",
        )
        db_session.add(job)
        await db_session.flush()

        result = await EligibilityEvaluator.evaluate_job(db_session, job)

        assert result.passed is True
        assert result.lifecycle_status == JobLifecycleStatus.PREFILTERED
        assert result.country_code == country_code
        assert result.remote_status == RemoteStatus.REMOTE
        assert result.rejection_rules == []

    @pytest.mark.parametrize(
        ("country_code", "location_text", "description"),
        [
            ("IN", "Bengaluru, India", "Remote contract backend work."),
            (None, "India", "Freelance Python developer needed."),
            (None, None, "Contract developer located in India for 4 weeks."),
            ("JP", "Tokyo, Japan", "Remote engineering task."),
            (None, "Japan", "Freelance frontend developer."),
            ("AE", "Dubai, UAE", "Freelance cloud architect."),
            ("SA", "Riyadh, Saudi Arabia", "Short-term contract."),
            (None, "Middle East", "Freelance DevOps role."),
            (None, None, "Contract available in Middle East only."),
        ],
    )
    async def test_excluded_markets_india_middle_east_japan_hard_reject_with_evidence(
        self,
        db_session: AsyncSession,
        country_code: str | None,
        location_text: str | None,
        description: str,
    ) -> None:
        source = await _create_approved_source(db_session)
        job = Job(
            primary_source_id=source.id,
            canonical_url=f"https://jobs.example.org/{uuid.uuid4()}",
            title="Freelance Software Consultant",
            description=description,
            country_code=country_code,
            location_text=location_text,
            dedupe_fingerprint=f"fp-{uuid.uuid4()}",
        )
        db_session.add(job)
        await db_session.flush()

        result = await EligibilityEvaluator.evaluate_job(db_session, job)

        assert result.passed is False
        assert result.lifecycle_status == JobLifecycleStatus.REJECTED
        assert "EXCLUDED_MARKET" in result.rejection_rules
        assert result.evidence_count >= 1

        evidences = (
            await db_session.execute(
                select(JobEvidence).where(
                    JobEvidence.job_id == job.id,
                    JobEvidence.evidence_type == "location",
                )
            )
        ).scalars().all()
        assert len(evidences) >= 1
        assert evidences[0].quoted_text.strip() != ""

    async def test_missing_country_remote_and_budget_stay_unknown_and_are_not_rejected(
        self,
        db_session: AsyncSession,
    ) -> None:
        source = await _create_approved_source(db_session)
        # Include a personal/company name ("Tanaka Solutions") without location phrase
        # to verify market filter does not infer excluded country from names.
        job = Job(
            primary_source_id=source.id,
            canonical_url=f"https://jobs.example.org/{uuid.uuid4()}",
            title="Build Webhook Integration for Tanaka Solutions",
            description="Need a contractor to integrate Stripe webhooks with our Python service.",
            country_code=None,
            location_text=None,
            budget_min=None,
            budget_max=None,
            budget_status=BudgetStatus.UNKNOWN,
            remote_status=RemoteStatus.UNKNOWN,
            dedupe_fingerprint=f"fp-{uuid.uuid4()}",
        )
        db_session.add(job)
        await db_session.flush()

        result = await EligibilityEvaluator.evaluate_job(db_session, job)

        assert result.passed is True
        assert result.lifecycle_status == JobLifecycleStatus.PREFILTERED
        assert result.country_code is None
        assert result.remote_status == RemoteStatus.UNKNOWN
        assert result.budget_status == BudgetStatus.UNKNOWN
        assert result.engagement_type == EngagementType.CONTRACT
        assert result.rejection_rules == []

    @pytest.mark.parametrize(
        ("title", "description", "expected_rule", "expected_evidence_type"),
        [
            (
                "Backend Python Developer",
                "This is a permanent full-time employee position with benefits.",
                "FULL_TIME_ROLE",
                "contract_type",
            ),
            (
                "React Engineer",
                "Must work onsite at our New York office 5 days a week.",
                "ONSITE_REQUIRED",
                "remote_requirement",
            ),
            (
                "Cloud Engineer",
                "Contractor must relocate to Austin before start date.",
                "RELOCATION_REQUIRED",
                "remote_requirement",
            ),
        ],
    )
    async def test_full_time_onsite_and_relocation_hard_reject_with_evidence(
        self,
        db_session: AsyncSession,
        title: str,
        description: str,
        expected_rule: str,
        expected_evidence_type: str,
    ) -> None:
        source = await _create_approved_source(db_session)
        job = Job(
            primary_source_id=source.id,
            canonical_url=f"https://jobs.example.org/{uuid.uuid4()}",
            title=title,
            description=description,
            country_code="US",
            location_text="United States",
            dedupe_fingerprint=f"fp-{uuid.uuid4()}",
        )
        db_session.add(job)
        await db_session.flush()

        result = await EligibilityEvaluator.evaluate_job(db_session, job)

        assert result.passed is False
        assert result.lifecycle_status == JobLifecycleStatus.REJECTED
        assert expected_rule in result.rejection_rules

        evidences = (
            await db_session.execute(
                select(JobEvidence).where(
                    JobEvidence.job_id == job.id,
                    JobEvidence.evidence_type == expected_evidence_type,
                )
            )
        ).scalars().all()
        assert len(evidences) >= 1
        assert evidences[0].quoted_text.strip() != ""

    async def test_negated_exclusion_phrases_do_not_trigger_hard_reject(
        self,
        db_session: AsyncSession,
    ) -> None:
        source = await _create_approved_source(db_session)
        job = Job(
            primary_source_id=source.id,
            canonical_url=f"https://jobs.example.org/{uuid.uuid4()}",
            title="Freelance FastAPI Microservice Contract",
            description="Not full-time, not onsite, and no relocation required. 100% remote.",
            country_code="US",
            location_text="United States",
            dedupe_fingerprint=f"fp-{uuid.uuid4()}",
        )
        db_session.add(job)
        await db_session.flush()

        result = await EligibilityEvaluator.evaluate_job(db_session, job)

        assert result.passed is True
        assert result.lifecycle_status == JobLifecycleStatus.PREFILTERED
        assert result.remote_status == RemoteStatus.REMOTE
        assert result.rejection_rules == []


class TestLifecycleTransitions:
    """Verify backward lifecycle transition guard and intentional reanalysis override."""

    async def test_backward_transition_rejected_unless_intentional_reanalysis_version(
        self,
        db_session: AsyncSession,
    ) -> None:
        source = await _create_approved_source(db_session)
        job = Job(
            primary_source_id=source.id,
            canonical_url=f"https://jobs.example.org/{uuid.uuid4()}",
            title="Async Worker Pipeline Contract",
            description="Freelance remote contract.",
            lifecycle_status=JobLifecycleStatus.DISCOVERED,
            dedupe_fingerprint=f"fp-{uuid.uuid4()}",
        )
        db_session.add(job)
        await db_session.flush()

        await transition_job_lifecycle(db_session, job, JobLifecycleStatus.PREFILTERED)
        await transition_job_lifecycle(db_session, job, JobLifecycleStatus.ANALYSIS_PENDING)
        await transition_job_lifecycle(db_session, job, JobLifecycleStatus.ANALYZED)
        await transition_job_lifecycle(db_session, job, JobLifecycleStatus.QUALIFIED)
        assert job.lifecycle_status == JobLifecycleStatus.QUALIFIED

        # Backward transitions without reanalysis_version must fail with ConflictError (409)
        for illegal_target in (
            JobLifecycleStatus.PREFILTERED,
            JobLifecycleStatus.DISCOVERED,
            JobLifecycleStatus.ANALYSIS_PENDING,
            JobLifecycleStatus.ANALYZED,
        ):
            with pytest.raises(ConflictError) as exc_info:
                await transition_job_lifecycle(db_session, job, illegal_target)
            assert exc_info.value.status_code == 409
            assert job.lifecycle_status == JobLifecycleStatus.QUALIFIED

        # Intentional reanalysis_version permits moving back to ANALYSIS_PENDING or DEEP_ANALYSIS_PENDING
        audit_ev = await transition_job_lifecycle(
            db_session,
            job,
            JobLifecycleStatus.ANALYSIS_PENDING,
            actor_type="OPERATOR",
            actor_id="operator",
            reanalysis_version="v2.1",
            reason="Prompt schema upgraded to v2.1",
        )
        assert job.lifecycle_status == JobLifecycleStatus.ANALYSIS_PENDING
        assert isinstance(audit_ev, AuditEvent)
        assert audit_ev.before_json == {"lifecycle_status": "QUALIFIED"}
        assert audit_ev.after_json == {
            "lifecycle_status": "ANALYSIS_PENDING",
            "reanalysis_version": "v2.1",
        }

        # Archived jobs cannot be reanalyzed even with reanalysis_version
        await transition_job_lifecycle(db_session, job, JobLifecycleStatus.ARCHIVED)
        with pytest.raises(ConflictError):
            await transition_job_lifecycle(
                db_session,
                job,
                JobLifecycleStatus.ANALYSIS_PENDING,
                reanalysis_version="v2.2",
            )
