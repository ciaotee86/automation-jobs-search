"""Phase 4 unit tests for deterministic 100-pt scoring rubric, disposition overrides, and PriorityQueueService."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings
from backend.db.models import (
    AuditEvent,
    Capability,
    Contact,
    Job,
    JobAnalysis,
    JobEvidence,
    JobScore,
    PriorityQueueItem,
    Source,
    SystemSetting,
)
from backend.db.models.enums import (
    AccessMethod,
    AnalysisKind,
    BudgetStatus,
    CapabilityLevel,
    ContactStatus,
    DemandType,
    Disposition,
    EngagementType,
    HiringStatus,
    JobLifecycleStatus,
    PolicyStatus,
    RemoteStatus,
    SourceHealthStatus,
    SourceType,
)
from backend.modules.qualification.scorer import compute_job_score
from backend.modules.qualification.service import QualificationService
from backend.modules.queueing.priority_queue import PriorityQueueService


def _make_capability(
    *,
    service_group: str,
    capability_name: str,
    level: CapabilityLevel,
) -> Capability:
    return Capability(
        id=uuid.uuid4(),
        service_group=service_group,
        capability_name=capability_name,
        level=level,
        evidence_description="Verified delivery evidence.",
        limitations="Bounded short-term scope.",
        active=True,
        version="v1",
    )


def _make_job(
    source_id: uuid.UUID,
    *,
    title: str = "Remote FastAPI Webhook Contractor",
    description: str = (
        "Need an experienced freelance engineer to integrate REST APIs, webhook events, "
        "automated retries, and structured logging into our existing Python backend."
    ),
    country_code: str | None = "US",
    location_text: str | None = "Remote (US)",
    remote_status: RemoteStatus = RemoteStatus.REMOTE,
    engagement_type: EngagementType = EngagementType.CONTRACT,
    demand_type: DemandType = DemandType.ACTIVE,
    hiring_status: HiringStatus = HiringStatus.OPEN,
    budget_status: BudgetStatus = BudgetStatus.KNOWN,
    budget_min: Decimal | None = Decimal("2000.00"),
    budget_max: Decimal | None = Decimal("3500.00"),
    budget_currency: str | None = "USD",
    duration_min_days: int | None = 7,
    duration_max_days: int | None = 21,
    contact_status: ContactStatus | None = ContactStatus.GMAIL_READY,
    lifecycle_status: JobLifecycleStatus = JobLifecycleStatus.ANALYZED,
    availability_confidence: Decimal = Decimal("0.900"),
    last_activity_at: datetime | None = None,
) -> Job:
    return Job(
        id=uuid.uuid4(),
        primary_source_id=source_id,
        canonical_url=f"https://jobs.example.org/post/{uuid.uuid4()}",
        title=title,
        description=description,
        country_code=country_code,
        location_text=location_text,
        remote_status=remote_status,
        engagement_type=engagement_type,
        demand_type=demand_type,
        hiring_status=hiring_status,
        budget_status=budget_status,
        budget_min=budget_min,
        budget_max=budget_max,
        budget_currency=budget_currency,
        duration_min_days=duration_min_days,
        duration_max_days=duration_max_days,
        contact_status=contact_status,
        lifecycle_status=lifecycle_status,
        availability_confidence=availability_confidence,
        last_activity_at=last_activity_at,
        dedupe_fingerprint=f"fp-{uuid.uuid4()}",
    )


async def _seed_approved_source(session: AsyncSession) -> Source:
    source = Source(
        name=f"Scoring Source {uuid.uuid4().hex[:6]}",
        source_type=SourceType.JOB_BOARD,
        base_url=f"https://scoring-{uuid.uuid4().hex[:6]}.example.org/feed",
        access_method=AccessMethod.MANUAL_IMPORT,
        policy_status=PolicyStatus.APPROVED,
        policy_evidence_url="https://example.org/terms",
        policy_reviewed_by="operator",
        enabled=True,
        scan_interval_seconds=3600,
        health_status=SourceHealthStatus.HEALTHY,
    )
    session.add(source)
    await session.flush()
    return source


class TestDeterministicScoringRubric:
    """Verify hardcoded 100-point rubric components, budget_unknown neutral 7.50, and hard-reject overrides."""

    def test_100_point_rubric_priority_and_review_hardcoded_scores(self) -> None:
        source_id = uuid.uuid4()
        cap_l1 = _make_capability(
            service_group="Automation",
            capability_name="Webhook Integration",
            level=CapabilityLevel.L1_PROVEN,
        )
        cap_l2 = _make_capability(
            service_group="AI",
            capability_name="LLM Extraction",
            level=CapabilityLevel.L2_AI_ASSISTED,
        )
        cap_l4 = _make_capability(
            service_group="Out of Scope",
            capability_name="Large Multi-Tenant SaaS",
            level=CapabilityLevel.L4_OUT_OF_SCOPE,
        )

        # Case 1: PRIORITY (98.00 = 28.00 + 20.00 + 15.00 + 15.00 + 10.00 + 10.00)
        job_priority = _make_job(source_id)
        evidences_two = [
            JobEvidence(
                job_id=job_priority.id,
                evidence_type="demand_signal",
                field_name="description",
                quoted_text="Hiring immediately for webhook integration.",
                source_url=job_priority.canonical_url,
            ),
            JobEvidence(
                job_id=job_priority.id,
                evidence_type="contact",
                field_name="email_address",
                quoted_text="Send proposal to ops@client.example",
                source_url=job_priority.canonical_url,
            ),
        ]
        analysis_priority = JobAnalysis(
            job_id=job_priority.id,
            analysis_kind=AnalysisKind.INITIAL_BATCH,
            analysis_version="v1",
            provider="gemini",
            model="gemini-2.5-flash",
            prompt_version="p1",
            schema_version="s1",
            input_hash="hash-1",
            result_json={
                "demand_type": "ACTIVE",
                "deliverables": ["Webhook receiver", "Retry queue", "Unit test suite"],
                "capability_matches": [
                    {"capability_id": str(cap_l1.id), "fit": "strong"},
                    {"capability_id": str(cap_l2.id), "fit": "strong"},
                ],
                "missing_information": [],
                "risks": [],
            },
        )
        contact_gmail = Contact(
            job_id=job_priority.id,
            email_address="ops@client.example",
            email_normalized="ops@client.example",
            contact_status=ContactStatus.GMAIL_READY,
            evidence_text="Send proposal to ops@client.example",
        )

        res_priority = compute_job_score(
            job_priority,
            analysis=analysis_priority,
            evidences=evidences_two,
            capabilities=[cap_l1, cap_l2, cap_l4],
            contacts=[contact_gmail],
        )

        assert res_priority.skill_fit_score == Decimal("28.00")
        assert res_priority.scope_score == Decimal("20.00")
        assert res_priority.demand_score == Decimal("15.00")
        assert res_priority.budget_score == Decimal("15.00")
        assert res_priority.contact_score == Decimal("10.00")
        assert res_priority.delivery_fit_score == Decimal("10.00")
        assert res_priority.total_score == Decimal("98.00")
        assert res_priority.disposition == Disposition.PRIORITY
        assert res_priority.hard_rejection_rules == []

        # Case 2: REVIEW (65.00 = 15.00 + 17.50 + 11.00 + 7.50 + 4.00 + 10.00)
        job_review = _make_job(
            source_id,
            demand_type=DemandType.POTENTIAL,
            engagement_type=EngagementType.FREELANCE,
            budget_status=BudgetStatus.UNKNOWN,
            budget_min=None,
            budget_max=None,
            budget_currency=None,
            duration_min_days=None,
            duration_max_days=30,
            contact_status=ContactStatus.PLATFORM_ONLY,
        )
        evidences_one = [
            JobEvidence(
                job_id=job_review.id,
                evidence_type="raw_capture",
                field_name="description",
                quoted_text="Planning a short-term freelance web integration.",
                source_url=job_review.canonical_url,
            )
        ]
        analysis_review = JobAnalysis(
            job_id=job_review.id,
            analysis_kind=AnalysisKind.INITIAL_BATCH,
            analysis_version="v1",
            provider="gemini",
            model="gemini-2.5-flash",
            prompt_version="p1",
            schema_version="s1",
            input_hash="hash-2",
            result_json={
                "demand_type": "POTENTIAL",
                "deliverables": ["API adapter", "Docs", "Tests"],
                "capability_matches": [
                    {"capability_id": str(cap_l1.id), "fit": "strong"},
                ],
                "missing_information": ["budget"],
                "risks": [],
            },
        )
        contact_platform = Contact(
            job_id=job_review.id,
            contact_status=ContactStatus.PLATFORM_ONLY,
            evidence_text="Apply via platform portal.",
        )

        res_review = compute_job_score(
            job_review,
            analysis=analysis_review,
            evidences=evidences_one,
            capabilities=[cap_l1, cap_l2, cap_l4],
            contacts=[contact_platform],
        )

        assert res_review.skill_fit_score == Decimal("15.00")
        assert res_review.scope_score == Decimal("17.50")
        assert res_review.demand_score == Decimal("11.00")
        assert res_review.budget_score == Decimal("7.50")
        assert res_review.contact_score == Decimal("4.00")
        assert res_review.delivery_fit_score == Decimal("10.00")
        assert res_review.total_score == Decimal("65.00")
        assert res_review.disposition == Disposition.REVIEW

        # Case 3: L4 out-of-scope penalty clamps skill_fit to 0.00 -> REJECT
        job_l4 = _make_job(
            source_id,
            demand_type=DemandType.UNKNOWN,
            budget_status=BudgetStatus.UNKNOWN,
            budget_min=None,
            budget_max=None,
            budget_currency=None,
            duration_min_days=None,
            duration_max_days=None,
            contact_status=ContactStatus.REJECTED,
        )
        analysis_l4 = JobAnalysis(
            job_id=job_l4.id,
            analysis_kind=AnalysisKind.INITIAL_BATCH,
            analysis_version="v1",
            provider="gemini",
            model="gemini-2.5-flash",
            prompt_version="p1",
            schema_version="s1",
            input_hash="hash-3",
            result_json={
                "deliverables": [],
                "capability_matches": [{"capability_id": str(cap_l4.id), "fit": "strong"}],
                "missing_information": ["budget", "timeline"],
                "risks": [{"type": "scope", "severity": "high"}],
            },
        )
        res_l4 = compute_job_score(
            job_l4,
            analysis=analysis_l4,
            evidences=[],
            capabilities=[cap_l1, cap_l4],
            contacts=[],
        )
        assert res_l4.skill_fit_score == Decimal("0.00")
        assert res_l4.reason_json["components"]["skill_fit"]["l4_triggered"] is True
        assert res_l4.total_score < Decimal("60.00")
        assert res_l4.disposition == Disposition.REJECT

    def test_budget_unknown_receives_neutral_7_50_not_zero_or_rejected(self) -> None:
        source_id = uuid.uuid4()
        cap_l1 = _make_capability(
            service_group="Automation",
            capability_name="Python APIs",
            level=CapabilityLevel.L1_PROVEN,
        )
        cap_l2 = _make_capability(
            service_group="AI",
            capability_name="Prompt Pipelines",
            level=CapabilityLevel.L2_AI_ASSISTED,
        )
        job = _make_job(
            source_id,
            budget_status=BudgetStatus.UNKNOWN,
            budget_min=None,
            budget_max=None,
            budget_currency=None,
            contact_status=ContactStatus.GMAIL_READY,
        )
        evidences = [
            JobEvidence(
                job_id=job.id,
                evidence_type="demand_signal",
                field_name="description",
                quoted_text="Immediate short-term contract need.",
                source_url=job.canonical_url,
            ),
            JobEvidence(
                job_id=job.id,
                evidence_type="contact",
                field_name="email_address",
                quoted_text="team@client.example",
                source_url=job.canonical_url,
            ),
        ]
        analysis = JobAnalysis(
            job_id=job.id,
            analysis_kind=AnalysisKind.INITIAL_BATCH,
            analysis_version="v1",
            provider="gemini",
            model="gemini-2.5-flash",
            prompt_version="p1",
            schema_version="s1",
            input_hash="hash-budget-unknown",
            result_json={
                "demand_type": "ACTIVE",
                "deliverables": ["Connector", "Logging", "Tests"],
                "capability_matches": [
                    {"capability_id": str(cap_l1.id), "fit": "strong"},
                    {"capability_id": str(cap_l2.id), "fit": "strong"},
                ],
                "budget": {"status": "unknown", "min": None, "max": None, "currency": None},
                "missing_information": [],
            },
        )
        contact = Contact(
            job_id=job.id,
            email_address="team@client.example",
            email_normalized="team@client.example",
            contact_status=ContactStatus.GMAIL_READY,
            evidence_text="team@client.example",
        )

        res = compute_job_score(
            job,
            analysis=analysis,
            evidences=evidences,
            capabilities=[cap_l1, cap_l2],
            contacts=[contact],
        )

        # 28.00 + 20.00 + 15.00 + 7.50 + 10.00 + 10.00 = 90.50
        assert res.budget_score == Decimal("7.50")
        assert res.total_score == Decimal("90.50")
        assert res.disposition == Disposition.PRIORITY
        assert res.hard_rejection_rules == []
        assert res.reason_json["components"]["budget_transparency"]["neutral_unknown_applied"] is True

    @pytest.mark.parametrize(
        ("overrides", "expected_rule", "expected_delivery"),
        [
            (
                {"engagement_type": EngagementType.FULL_TIME},
                "FULL_TIME_ROLE",
                Decimal("7.00"),
            ),
            (
                {"remote_status": RemoteStatus.ONSITE},
                "ONSITE_REQUIRED",
                Decimal("6.00"),
            ),
            (
                {"country_code": "IN", "location_text": "Bangalore, India"},
                "EXCLUDED_MARKET",
                Decimal("10.00"),
            ),
            (
                {"hiring_status": HiringStatus.CLOSED},
                "HIRING_CLOSED",
                Decimal("10.00"),
            ),
        ],
    )
    def test_hard_eligibility_rejection_overrides_high_rubric_score(
        self,
        overrides: dict[str, Any],
        expected_rule: str,
        expected_delivery: Decimal,
    ) -> None:
        source_id = uuid.uuid4()
        cap_l1 = _make_capability(
            service_group="Automation",
            capability_name="Webhook Integration",
            level=CapabilityLevel.L1_PROVEN,
        )
        cap_l2 = _make_capability(
            service_group="AI",
            capability_name="LLM Extraction",
            level=CapabilityLevel.L2_AI_ASSISTED,
        )
        job = _make_job(source_id, **overrides)
        evidences = [
            JobEvidence(
                job_id=job.id,
                evidence_type="demand_signal",
                field_name="description",
                quoted_text="Urgent engineering integration.",
                source_url=job.canonical_url,
            ),
            JobEvidence(
                job_id=job.id,
                evidence_type="contact",
                field_name="email_address",
                quoted_text="lead@client.example",
                source_url=job.canonical_url,
            ),
        ]
        analysis = JobAnalysis(
            job_id=job.id,
            analysis_kind=AnalysisKind.INITIAL_BATCH,
            analysis_version="v1",
            provider="gemini",
            model="gemini-2.5-flash",
            prompt_version="p1",
            schema_version="s1",
            input_hash="hash-hard-reject",
            result_json={
                "demand_type": "ACTIVE",
                "deliverables": ["API", "Queue", "Tests"],
                "capability_matches": [
                    {"capability_id": str(cap_l1.id), "fit": "strong"},
                    {"capability_id": str(cap_l2.id), "fit": "strong"},
                ],
                "missing_information": [],
            },
        )
        contact = Contact(
            job_id=job.id,
            email_address="lead@client.example",
            email_normalized="lead@client.example",
            contact_status=ContactStatus.GMAIL_READY,
            evidence_text="lead@client.example",
        )

        res = compute_job_score(
            job,
            analysis=analysis,
            evidences=evidences,
            capabilities=[cap_l1, cap_l2],
            contacts=[contact],
        )

        expected_total = Decimal("88.00") + expected_delivery
        assert res.delivery_fit_score == expected_delivery
        assert res.total_score == expected_total
        assert res.total_score >= Decimal("80.00")
        assert res.disposition == Disposition.REJECT
        assert expected_rule in res.hard_rejection_rules
        assert res.reason_json["hard_override_rejected"] is True


class TestManualDispositionOverrideApi:
    """Verify PATCH /api/v1/jobs/{id}/disposition validation and original JobScore preservation."""

    async def test_manual_disposition_override_requires_reason_and_preserves_original_score(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
        db_session: AsyncSession,
    ) -> None:
        source = await _seed_approved_source(db_session)
        job = _make_job(
            source.id,
            demand_type=DemandType.POTENTIAL,
            engagement_type=EngagementType.FREELANCE,
            budget_status=BudgetStatus.UNKNOWN,
            budget_min=None,
            budget_max=None,
            budget_currency=None,
            duration_min_days=None,
            duration_max_days=30,
            contact_status=ContactStatus.PLATFORM_ONLY,
            lifecycle_status=JobLifecycleStatus.ANALYZED,
        )
        db_session.add(job)
        await db_session.flush()

        cap = (
            await db_session.execute(
                select(Capability).where(Capability.level == CapabilityLevel.L1_PROVEN).limit(1)
            )
        ).scalar_one()

        ev = JobEvidence(
            job_id=job.id,
            evidence_type="raw_capture",
            field_name="description",
            quoted_text="Short-term freelance webhook project.",
            source_url=job.canonical_url,
        )
        analysis = JobAnalysis(
            job_id=job.id,
            analysis_kind=AnalysisKind.INITIAL_BATCH,
            analysis_version="v1",
            provider="gemini",
            model="gemini-2.5-flash",
            prompt_version="p1",
            schema_version="s1",
            input_hash="hash-override-1",
            result_json={
                "demand_type": "POTENTIAL",
                "deliverables": ["API adapter", "Docs", "Tests"],
                "capability_matches": [{"capability_id": str(cap.id), "fit": "strong"}],
                "missing_information": ["budget"],
                "risks": [],
            },
        )
        contact = Contact(
            job_id=job.id,
            contact_status=ContactStatus.PLATFORM_ONLY,
            evidence_text="Platform only",
        )
        db_session.add_all([ev, analysis, contact])
        await db_session.flush()

        original_score = await QualificationService.score_job(
            db_session, job, analysis=analysis, commit=True
        )
        job_id = job.id
        original_score_id = original_score.id
        assert original_score.total_score == Decimal("65.00")
        assert original_score.disposition == Disposition.REVIEW
        assert original_score.is_manual_override is False
        assert job.lifecycle_status == JobLifecycleStatus.QUALIFIED

        # 1) Empty / whitespace / short reason rejected with 422 VALIDATION_ERROR
        for bad_reason in ("", "   ", "ab"):
            bad_resp = await client.patch(
                f"/api/v1/jobs/{job_id}/disposition",
                headers=auth_headers,
                json={"disposition": "PRIORITY", "reason": bad_reason},
            )
            assert bad_resp.status_code == 422
            assert bad_resp.json()["error"]["code"] == "VALIDATION_ERROR"

        # 2) Valid override inserts a new override row and preserves original row untouched
        ok_resp = await client.patch(
            f"/api/v1/jobs/{job_id}/disposition",
            headers={**auth_headers, "X-Correlation-ID": "corr-override-01"},
            json={
                "disposition": "PRIORITY",
                "reason": "High strategic fit with repeat client domain.",
            },
        )
        assert ok_resp.status_code == 200
        detail = ok_resp.json()["data"]
        assert detail["disposition"] == "PRIORITY"
        assert detail["latest_score"]["is_manual_override"] is True
        assert detail["latest_score"]["disposition"] == "PRIORITY"
        assert detail["latest_score"]["total_score"] == 65.0
        assert (
            detail["latest_score"]["override_reason"]
            == "High strategic fit with repeat client domain."
        )
        assert detail["latest_score"]["overridden_by"] == "operator"
        assert len(detail["scores"]) == 2

        db_session.expire_all()
        persisted_scores = (
            await db_session.execute(
                select(JobScore)
                .where(JobScore.job_id == job_id)
                .order_by(JobScore.created_at.asc(), JobScore.id.asc())
            )
        ).scalars().all()
        assert len(persisted_scores) == 2

        untouched_orig = await db_session.get(JobScore, original_score_id)
        assert untouched_orig is not None
        assert untouched_orig.disposition == Disposition.REVIEW
        assert untouched_orig.is_manual_override is False
        assert untouched_orig.override_reason is None
        assert untouched_orig.overridden_by is None
        assert untouched_orig.total_score == Decimal("65.00")

        audit_row = (
            await db_session.execute(
                select(AuditEvent).where(
                    AuditEvent.entity_type == "job",
                    AuditEvent.entity_id == str(job_id),
                    AuditEvent.action == "MANUAL_DISPOSITION_OVERRIDE",
                )
            )
        ).scalar_one_or_none()
        assert audit_row is not None
        assert audit_row.before_json["disposition"] == "REVIEW"
        assert audit_row.after_json["disposition"] == "PRIORITY"
        assert audit_row.correlation_id == "corr-override-01"


class TestPriorityQueueRankingAndQuota:
    """Verify PriorityQueueService deterministic ranking and daily Deep-Analysis quota enforcement."""

    async def test_ranks_by_score_evidence_confidence_freshness_and_enforces_daily_quota(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
        db_session: AsyncSession,
        test_settings: Settings,
    ) -> None:
        source = await _seed_approved_source(db_session)
        now = datetime(2026, 12, 13, 10, 0, 0, tzinfo=timezone.utc)

        # Configure daily quota = 2
        quota_row = (
            await db_session.execute(
                select(SystemSetting).where(SystemSetting.key == "deep_analysis_daily_quota")
            )
        ).scalar_one()
        quota_row.value_json = {"value": 2}
        await db_session.flush()

        job_top = _make_job(
            source.id,
            title="Rank 1 Highest Score",
            lifecycle_status=JobLifecycleStatus.QUALIFIED,
            availability_confidence=Decimal("0.500"),
            last_activity_at=now - timedelta(days=10),
        )
        job_conf = _make_job(
            source.id,
            title="Rank 2 Higher Confidence Tie-Breaker",
            lifecycle_status=JobLifecycleStatus.QUALIFIED,
            availability_confidence=Decimal("0.950"),
            last_activity_at=now - timedelta(days=9),
        )
        job_fresh = _make_job(
            source.id,
            title="Rank 3 Fresher Activity Tie-Breaker",
            lifecycle_status=JobLifecycleStatus.QUALIFIED,
            availability_confidence=Decimal("0.700"),
            last_activity_at=now - timedelta(hours=2),
        )
        job_old = _make_job(
            source.id,
            title="Rank 4 Older Activity",
            lifecycle_status=JobLifecycleStatus.QUALIFIED,
            availability_confidence=Decimal("0.700"),
            last_activity_at=now - timedelta(days=6),
        )
        db_session.add_all([job_old, job_fresh, job_conf, job_top])
        await db_session.flush()

        await PriorityQueueService.enqueue_job(
            db_session,
            job_old,
            score_snapshot=Decimal("85.00"),
            evidence_confidence=Decimal("0.700"),
            freshness_at=now - timedelta(days=6),
        )
        await PriorityQueueService.enqueue_job(
            db_session,
            job_fresh,
            score_snapshot=Decimal("85.00"),
            evidence_confidence=Decimal("0.700"),
            freshness_at=now - timedelta(hours=2),
        )
        await PriorityQueueService.enqueue_job(
            db_session,
            job_conf,
            score_snapshot=Decimal("85.00"),
            evidence_confidence=Decimal("0.950"),
            freshness_at=now - timedelta(days=9),
        )
        await PriorityQueueService.enqueue_job(
            db_session,
            job_top,
            score_snapshot=Decimal("92.00"),
            evidence_confidence=Decimal("0.500"),
            freshness_at=now - timedelta(days=10),
            commit=True,
        )

        # Verify API visibility & deterministic 1..4 ranking
        q_resp_before = await client.get("/api/v1/priority-queue", headers=auth_headers)
        assert q_resp_before.status_code == 200
        q_data_before = q_resp_before.json()["data"]
        assert q_data_before["daily_quota_limit"] == 2
        assert q_data_before["daily_quota_used"] == 0
        assert q_data_before["daily_quota_remaining"] == 2
        assert [(item["priority_rank"], item["job_title"]) for item in q_data_before["items"]] == [
            (1, "Rank 1 Highest Score"),
            (2, "Rank 2 Higher Confidence Tie-Breaker"),
            (3, "Rank 3 Fresher Activity Tie-Breaker"),
            (4, "Rank 4 Older Activity"),
        ]

        # Allocate daily Deep-Analysis slots -> strictly capped at 2
        allocated = await PriorityQueueService.allocate_daily_deep_analysis(
            db_session,
            settings=test_settings,
            now=now,
            commit=True,
        )
        assert [item.job_id for item in allocated] == [job_top.id, job_conf.id]

        await db_session.refresh(job_top)
        await db_session.refresh(job_conf)
        await db_session.refresh(job_fresh)
        await db_session.refresh(job_old)
        assert job_top.lifecycle_status == JobLifecycleStatus.DEEP_ANALYSIS_PENDING
        assert job_conf.lifecycle_status == JobLifecycleStatus.DEEP_ANALYSIS_PENDING
        assert job_fresh.lifecycle_status == JobLifecycleStatus.QUALIFIED
        assert job_old.lifecycle_status == JobLifecycleStatus.QUALIFIED

        # Remaining QUEUED items rerank to 1, 2
        remaining_queued = (
            await db_session.execute(
                select(PriorityQueueItem)
                .where(PriorityQueueItem.status == "QUEUED")
                .order_by(PriorityQueueItem.priority_rank.asc())
            )
        ).scalars().all()
        assert [(item.priority_rank, item.job_id) for item in remaining_queued] == [
            (1, job_fresh.id),
            (2, job_old.id),
        ]

        # Second allocation on same UTC day must allocate 0 items
        second_alloc = await PriorityQueueService.allocate_daily_deep_analysis(
            db_session,
            settings=test_settings,
            now=now + timedelta(hours=1),
            commit=True,
        )
        assert second_alloc == []

        page_after = await PriorityQueueService.list_queue(
            db_session, settings=test_settings, now=now + timedelta(hours=1)
        )
        assert page_after.daily_quota_limit == 2
        assert page_after.daily_quota_used == 2
        assert page_after.daily_quota_remaining == 0
