"""Permanent Correction Pack v1.1 regression suite (T01-T18 + v2 contracts/APIs)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.apps.worker import main as worker_main
from backend.apps.worker.main import run_ai_batch_tick
from backend.core.config import Settings
from backend.core.errors import PolicyViolationError
from backend.db.models import (
    Capability,
    Contact,
    Job,
    JobAnalysis,
    JobEvidence,
    JobScore,
    OutreachMessage,
    PriorityQueueItem,
    RawRecord,
    Source,
)
from backend.db.models.enums import (
    AccessMethod,
    AnalysisKind,
    BudgetStatus,
    CapabilityLevel,
    ContactStatus,
    DeliveryMode,
    DemandType,
    Disposition,
    DraftStatus,
    DurationBucket,
    EligibilityStatus,
    EmploymentTerm,
    EngagementModel,
    EngagementType,
    HiringStatus,
    JobLifecycleStatus,
    OutreachMode,
    PolicyStatus,
    RemoteStatus,
    ScopeType,
    SourceHealthStatus,
    SourceType,
)
from backend.db.seed import seed_project_first_sources
from backend.db.session import get_session_factory
from backend.integrations.gemini.client import MockGeminiClient
from backend.integrations.source_adapters import ssrf
from backend.integrations.source_adapters.authorized_alert import parse_alert_email_payload
from backend.integrations.source_adapters.registry import build_adapter_for_source
from backend.modules.analysis.processor import BatchAnalysisProcessor
from backend.modules.analysis.schemas import (
    OUTPUT_SCHEMA_VERSION,
    OUTPUT_SCHEMA_VERSION_V2,
    JobAnalysisInputItem,
)
from backend.modules.contacts import validator as contact_validator
from backend.modules.contacts.service import ContactService
from backend.modules.discovery.scheduler import (
    AdaptiveScheduleCalculator,
    SchedulerService,
    SourceSignalMetrics,
)
from backend.modules.eligibility.evaluator import EligibilityEvaluator
from backend.modules.eligibility.rules import (
    classify_duration_bucket,
    classify_v2_dimensions,
    detect_employment_signal,
    detect_hard_reject_rules,
    detect_remote_status,
    has_freelance_evidence,
)
from backend.modules.outreach.policy_gate import (
    OutreachPolicyGate,
    compute_approval_version_hash,
)
from backend.modules.qualification.scorer import (
    BUDGET_UNKNOWN_NEUTRAL_SCORE,
    SCORE_VERSION,
    SCORE_VERSION_V2,
    compute_job_score,
)
from backend.modules.qualification.service import QualificationService
from backend.modules.queueing.priority_queue import PriorityQueueService
from backend.modules.sources.policy import approve_source, assert_source_scannable
from backend.modules.sources.service import SourceService


@pytest.fixture
def _stub_public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub DNS and MX resolution so no live network lookups occur."""
    monkeypatch.setattr(ssrf, "_default_dns_resolver", lambda _host: ["93.184.216.34"])
    monkeypatch.setattr(contact_validator, "default_mx_resolver", lambda dom: [f"mx.{dom}"])


def _make_source(
    *,
    name: str = "Approved Project Source",
    source_type: SourceType = SourceType.PROJECT_MARKETPLACE,
    base_url: str = "https://projects.example.org/feed",
    access_method: AccessMethod = AccessMethod.AUTHORIZED_ALERT,
    policy_status: PolicyStatus = PolicyStatus.APPROVED,
    enabled: bool = True,
    config_json: dict[str, Any] | None = None,
) -> Source:
    return Source(
        id=uuid.uuid4(),
        name=name,
        source_type=source_type,
        base_url=base_url,
        access_method=access_method,
        policy_status=policy_status,
        policy_evidence_url="https://projects.example.org/tos",
        policy_reviewed_by="operator",
        enabled=enabled,
        scan_interval_seconds=3600,
        health_status=SourceHealthStatus.HEALTHY if enabled else SourceHealthStatus.PAUSED,
        config_json=config_json or {},
    )


def _make_job(
    source_id: uuid.UUID,
    *,
    title: str,
    description: str,
    country_code: str | None = "US",
    location_text: str | None = "Remote (US)",
    remote_status: RemoteStatus = RemoteStatus.UNKNOWN,
    engagement_type: EngagementType = EngagementType.UNKNOWN,
    engagement_model: EngagementModel = EngagementModel.UNKNOWN,
    employment_term: EmploymentTerm = EmploymentTerm.UNKNOWN,
    delivery_mode: DeliveryMode = DeliveryMode.UNKNOWN,
    scope_type: ScopeType = ScopeType.UNKNOWN,
    duration_bucket: DurationBucket = DurationBucket.UNKNOWN,
    eligibility_status: EligibilityStatus = EligibilityStatus.REVIEW,
    demand_type: DemandType = DemandType.ACTIVE,
    hiring_status: HiringStatus = HiringStatus.OPEN,
    budget_status: BudgetStatus = BudgetStatus.KNOWN,
    budget_min: Decimal | None = Decimal("1500.00"),
    budget_max: Decimal | None = Decimal("2500.00"),
    budget_currency: str | None = "USD",
    duration_min_days: int | None = None,
    duration_max_days: int | None = None,
    contact_status: ContactStatus | None = ContactStatus.GMAIL_READY,
    lifecycle_status: JobLifecycleStatus = JobLifecycleStatus.DISCOVERED,
    availability_confidence: Decimal = Decimal("0.900"),
) -> Job:
    return Job(
        id=uuid.uuid4(),
        primary_source_id=source_id,
        canonical_url=f"https://projects.example.org/item/{uuid.uuid4()}",
        title=title,
        description=description,
        country_code=country_code,
        location_text=location_text,
        remote_status=remote_status,
        engagement_type=engagement_type,
        engagement_model=engagement_model,
        employment_term=employment_term,
        delivery_mode=delivery_mode,
        scope_type=scope_type,
        duration_bucket=duration_bucket,
        eligibility_status=eligibility_status,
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
        dedupe_fingerprint=f"fp-{uuid.uuid4()}",
    )


def _make_l1_capability(name: str = "Python Automation & API Integration") -> Capability:
    return Capability(
        id=uuid.uuid4(),
        service_group="Business Automation & API Integration",
        capability_name=name,
        level=CapabilityLevel.L1_PROVEN,
        evidence_description="Proven REST/webhook/Next.js/Python automation delivery.",
        limitations="Bounded 1-8 week engagements.",
        active=True,
        version="v1",
    )


def _make_v1_analysis(
    job: Job,
    cap_id: uuid.UUID,
    *,
    demand_type: str = "active",
    engagement_type: str = "project",
    remote_status: str = "remote",
    min_days: int | None = 7,
    max_days: int | None = 14,
    budget_status: str = "known",
    budget_min: float | None = 1500.0,
    budget_max: float | None = 2500.0,
    budget_currency: str | None = "USD",
    deliverables: list[str] | None = None,
) -> JobAnalysis:
    return JobAnalysis(
        id=uuid.uuid4(),
        job_id=job.id,
        analysis_kind=AnalysisKind.INITIAL_BATCH,
        analysis_version="initial-batch.v1",
        provider="gemini",
        model="gemini-2.5-flash",
        prompt_version="initial-batch-prompt.v1",
        schema_version=OUTPUT_SCHEMA_VERSION,
        input_hash=f"hash-{uuid.uuid4()}",
        confidence=Decimal("0.920"),
        status="COMPLETED",
        result_json={
            "job_id": str(job.id),
            "demand_type": demand_type,
            "required_skills": [{"name": "Python", "importance": "required", "evidence_ids": []}],
            "deliverables": deliverables if deliverables is not None else [
                "Responsive site",
                "Contact form",
                "Deployment",
            ],
            "engagement_type": engagement_type,
            "remote_status": remote_status,
            "duration": {"min_days": min_days, "max_days": max_days, "confidence": 0.9},
            "budget": {
                "status": budget_status,
                "min": budget_min,
                "max": budget_max,
                "currency": budget_currency,
            },
            "capability_matches": [
                {"capability_id": str(cap_id), "fit": "strong", "reason": "Exact L1 match"},
                {"capability_id": str(cap_id), "fit": "strong", "reason": "Full stack fit"},
            ],
            "risks": [],
            "missing_information": [],
            "confidence": 0.92,
            "evidence_ids": [],
        },
    )


def _extract_batch_job_ids(user_content: str) -> list[str]:
    start = user_content.find("{")
    end = user_content.rfind("}")
    assert start != -1 and end != -1
    import json

    parsed = json.loads(user_content[start : end + 1])
    return [str(item["job_id"]) for item in parsed["jobs"]]


def _v1_result_payload(job_id: str, cap_id: str) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "demand_type": "active",
        "required_skills": [{"name": "Python", "importance": "required", "evidence_ids": []}],
        "deliverables": ["API connector", "Unit tests", "Deployment guide"],
        "engagement_type": "project",
        "remote_status": "remote",
        "duration": {"min_days": 5, "max_days": 14, "confidence": 0.85},
        "budget": {"status": "known", "min": 1200.0, "max": 2000.0, "currency": "USD"},
        "capability_matches": [
            {"capability_id": cap_id, "fit": "strong", "reason": "Proven L1 capability"},
            {"capability_id": cap_id, "fit": "strong", "reason": "Confirmed automation fit"},
        ],
        "risks": [],
        "missing_information": [],
        "confidence": 0.9,
        "evidence_ids": [],
    }


def _v2_result_payload(job_id: str, cap_id: str) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "engagement_model": "freelance_project",
        "employment_term": "short_term",
        "delivery_mode": "remote",
        "scope_type": "defined_deliverables",
        "duration_bucket": "short_1_8_weeks",
        "demand_type": "active",
        "required_skills": [{"name": "Python", "importance": "required", "evidence_ids": []}],
        "deliverables": ["API connector", "Unit tests", "Deployment guide"],
        "ongoing_responsibilities": [],
        "freelance_evidence": ["fixed-price project", "defined deliverables"],
        "employment_evidence": [],
        "onsite_travel_evidence": [],
        "location_evidence": ["Remote (US)"],
        "duration": {"min_days": 5, "max_days": 14, "confidence": 0.9},
        "budget": {"status": "known", "min": 1200.0, "max": 2000.0, "currency": "USD"},
        "capability_matches": [
            {"capability_id": cap_id, "fit": "strong", "reason": "Proven L1 capability"},
            {"capability_id": cap_id, "fit": "strong", "reason": "Confirmed automation fit"},
        ],
        "risks": [],
        "missing_information": [],
        "classification_reason": "Explicit fixed-price remote short-term project with deliverables.",
        "confidence": 0.93,
        "evidence_ids": [],
    }


class TestCriticalRegressionT01ToT12Classification:
    """T01-T12 regression checks for v1.1 project-first eligibility & scoring."""

    async def test_t01_remote_full_time_and_implicit_salary_benefits_rejected(
        self,
        db_session: AsyncSession,
    ) -> None:
        source = _make_source()
        db_session.add(source)
        await db_session.flush()

        explicit_ft = _make_job(
            source.id,
            title="Remote Full-Time Software Engineer",
            description="We are hiring a full-time software engineer. Work 100% remote.",
            remote_status=RemoteStatus.REMOTE,
        )
        implicit_emp = _make_job(
            source.id,
            title="Senior Backend Engineer (Remote)",
            description=(
                "Join our engineering team! Competitive salary, comprehensive health benefits "
                "and PTO, 40 hours/week working on our core SaaS product."
            ),
            remote_status=RemoteStatus.REMOTE,
        )
        db_session.add_all([explicit_ft, implicit_emp])
        await db_session.flush()

        res_ft = await EligibilityEvaluator.evaluate_job(db_session, explicit_ft)
        res_imp = await EligibilityEvaluator.evaluate_job(db_session, implicit_emp)

        assert res_ft.passed is False
        assert res_ft.lifecycle_status == JobLifecycleStatus.REJECTED
        assert res_ft.engagement_model == EngagementModel.EMPLOYEE
        assert res_ft.eligibility_status == EligibilityStatus.REJECT
        assert "FULL_TIME_ROLE" in res_ft.rejection_rules

        assert res_imp.passed is False
        assert res_imp.lifecycle_status == JobLifecycleStatus.REJECTED
        assert res_imp.engagement_model == EngagementModel.EMPLOYEE
        assert res_imp.eligibility_status == EligibilityStatus.REJECT
        assert "FULL_TIME_ROLE" in res_imp.rejection_rules
        emp_sig = detect_employment_signal(implicit_emp.description)
        assert emp_sig is not None and emp_sig[0] == "EMPLOYMENT_SIGNAL"

        scored_imp = compute_job_score(implicit_emp, score_version=SCORE_VERSION_V2)
        assert scored_imp.disposition == Disposition.REJECT

    async def test_t02_remote_permanent_developer_position_rejected(
        self,
        db_session: AsyncSession,
    ) -> None:
        source = _make_source()
        db_session.add(source)
        await db_session.flush()

        job = _make_job(
            source.id,
            title="Remote Permanent Python Developer",
            description="Permanent developer position working remotely with our product squad.",
            remote_status=RemoteStatus.REMOTE,
        )
        db_session.add(job)
        await db_session.flush()

        res = await EligibilityEvaluator.evaluate_job(db_session, job)
        assert res.passed is False
        assert res.lifecycle_status == JobLifecycleStatus.REJECTED
        assert res.engagement_model == EngagementModel.EMPLOYEE
        assert res.employment_term == EmploymentTerm.PERMANENT
        assert res.eligibility_status == EligibilityStatus.REJECT
        assert "FULL_TIME_ROLE" in res.rejection_rules

    async def test_t03_fixed_price_website_project_accepted_for_qualification(
        self,
        db_session: AsyncSession,
    ) -> None:
        source = _make_source()
        db_session.add(source)
        await db_session.flush()

        job = _make_job(
            source.id,
            title="Fixed-Price Next.js Marketing Website Project",
            description=(
                "Remote freelance project with defined deliverables: responsive landing page, "
                "contact form integration, and deployment within 2 weeks."
            ),
            budget_min=Decimal("2500.00"),
            budget_max=Decimal("3500.00"),
        )
        db_session.add(job)
        await db_session.flush()

        eval_res = await EligibilityEvaluator.evaluate_job(db_session, job)
        assert eval_res.passed is True
        assert eval_res.lifecycle_status == JobLifecycleStatus.PREFILTERED
        assert eval_res.engagement_model == EngagementModel.FREELANCE_PROJECT
        assert eval_res.delivery_mode == DeliveryMode.REMOTE
        assert eval_res.scope_type == ScopeType.DEFINED_DELIVERABLES
        assert eval_res.duration_bucket == DurationBucket.SHORT_1_8_WEEKS
        assert eval_res.eligibility_status == EligibilityStatus.ELIGIBLE

        cap = _make_l1_capability("Responsive Web Apps & Landing Pages")
        analysis = _make_v1_analysis(job, cap.id, engagement_type="project", min_days=7, max_days=14)
        ev1 = JobEvidence(
            job_id=job.id,
            evidence_type="contract_type",
            field_name="engagement_model",
            quoted_text="Fixed-Price Next.js Marketing Website Project",
            source_url=job.canonical_url,
        )
        ev2 = JobEvidence(
            job_id=job.id,
            evidence_type="demand_signal",
            field_name="deliverables",
            quoted_text="defined deliverables: responsive landing page",
            source_url=job.canonical_url,
        )
        score = compute_job_score(
            job,
            analysis=analysis,
            evidences=[ev1, ev2],
            capabilities=[cap],
            score_version=SCORE_VERSION_V2,
        )
        assert score.disposition == Disposition.PRIORITY
        assert score.total_score >= Decimal("80.00")

    async def test_t04_one_off_python_automation_task_accepted_if_capability_passes(
        self,
        db_session: AsyncSession,
    ) -> None:
        source = _make_source()
        db_session.add(source)
        await db_session.flush()

        job = _make_job(
            source.id,
            title="One-off Python Automation Script",
            description=(
                "Remote one-off task (3 days) with deliverables: build a Python script "
                "to sync webhook events into CSV and PostgreSQL."
            ),
        )
        db_session.add(job)
        await db_session.flush()

        eval_res = await EligibilityEvaluator.evaluate_job(db_session, job)
        assert eval_res.passed is True
        assert eval_res.engagement_model == EngagementModel.FREELANCE_PROJECT
        assert eval_res.employment_term == EmploymentTerm.ONE_OFF
        assert eval_res.duration_bucket == DurationBucket.MICRO_1_5_DAYS
        assert eval_res.eligibility_status == EligibilityStatus.ELIGIBLE

        l1_cap = _make_l1_capability("Python Automation")
        analysis_fit = _make_v1_analysis(job, l1_cap.id, min_days=2, max_days=3)
        ev = JobEvidence(
            job_id=job.id,
            evidence_type="contract_type",
            field_name="engagement_model",
            quoted_text="One-off Python Automation Script",
            source_url=job.canonical_url,
        )
        fit_score = compute_job_score(
            job,
            analysis=analysis_fit,
            evidences=[ev, ev],
            capabilities=[l1_cap],
            score_version=SCORE_VERSION_V2,
        )
        assert fit_score.disposition == Disposition.PRIORITY

        l4_cap = Capability(
            id=uuid.uuid4(),
            service_group="Out-of-Scope Systems",
            capability_name="Strict-SLA Embedded Kernel",
            level=CapabilityLevel.L4_OUT_OF_SCOPE,
            evidence_description="Out of scope",
            limitations="Never qualify",
            active=True,
            version="v1",
        )
        l4_job = _make_job(
            source.id,
            title="One-off Embedded Kernel Task",
            description="Remote one-off task (3 days) with deliverables: kernel module patch.",
            remote_status=RemoteStatus.REMOTE,
            engagement_type=EngagementType.PROJECT,
            engagement_model=EngagementModel.FREELANCE_PROJECT,
            delivery_mode=DeliveryMode.REMOTE,
            duration_bucket=DurationBucket.MICRO_1_5_DAYS,
            eligibility_status=EligibilityStatus.ELIGIBLE,
            duration_min_days=2,
            duration_max_days=3,
            budget_status=BudgetStatus.UNKNOWN,
            budget_min=None,
            budget_max=None,
            budget_currency=None,
            contact_status=ContactStatus.PLATFORM_ONLY,
        )
        analysis_l4 = _make_v1_analysis(
            l4_job,
            l4_cap.id,
            min_days=2,
            max_days=3,
            budget_status="unknown",
            budget_min=None,
            budget_max=None,
            budget_currency=None,
        )
        l4_score = compute_job_score(
            l4_job,
            analysis=analysis_l4,
            evidences=[ev],
            capabilities=[l4_cap],
            score_version=SCORE_VERSION_V2,
        )
        assert l4_score.skill_fit_score == Decimal("0.00")
        assert l4_score.disposition == Disposition.REJECT

    async def test_t05_short_term_freelance_api_integration_contract_eligible(
        self,
        db_session: AsyncSession,
    ) -> None:
        source = _make_source()
        db_session.add(source)
        await db_session.flush()

        job = _make_job(
            source.id,
            title="Short-Term Freelance API Integration Contract",
            description=(
                "Remote 3-week freelance contractor needed for REST API & webhook integration "
                "with defined milestones."
            ),
        )
        db_session.add(job)
        await db_session.flush()

        res = await EligibilityEvaluator.evaluate_job(db_session, job)
        assert res.passed is True
        assert res.engagement_model == EngagementModel.FREELANCE_CONTRACT
        assert res.employment_term == EmploymentTerm.SHORT_TERM
        assert res.duration_bucket == DurationBucket.SHORT_1_8_WEEKS
        assert res.eligibility_status == EligibilityStatus.ELIGIBLE

    async def test_t06_part_time_ongoing_employee_role_rejected(
        self,
        db_session: AsyncSession,
    ) -> None:
        source = _make_source()
        db_session.add(source)
        await db_session.flush()

        job = _make_job(
            source.id,
            title="Part-Time Ongoing Support Developer",
            description=(
                "Remote part-time employee position on monthly payroll with ongoing daily "
                "responsibilities and regular weekly hours."
            ),
        )
        db_session.add(job)
        await db_session.flush()

        res = await EligibilityEvaluator.evaluate_job(db_session, job)
        assert res.passed is False
        assert res.lifecycle_status == JobLifecycleStatus.REJECTED
        assert res.engagement_model == EngagementModel.EMPLOYEE
        assert res.eligibility_status == EligibilityStatus.REJECT
        assert "FULL_TIME_ROLE" in res.rejection_rules
        assert detect_employment_signal(job.description) == ("FULL_TIME_ROLE", "employee position")
        assert detect_employment_signal(
            "Remote part-time ongoing support role with regular weekly hours."
        ) == ("EMPLOYMENT_SIGNAL", "part-time + ongoing")

    async def test_t07_contract_to_hire_with_and_without_full_time_never_freelance(
        self,
        db_session: AsyncSession,
    ) -> None:
        source = _make_source()
        db_session.add(source)
        await db_session.flush()

        c2h_without_ft = _make_job(
            source.id,
            title="Remote 4-Week Contract-to-Hire Python Developer",
            description=(
                "Start on a 4-week remote contract-to-hire engagement with path to permanent "
                "staff conversion."
            ),
        )
        c2h_with_ft = _make_job(
            source.id,
            title="Remote Full-Time Contract-to-Hire Engineer",
            description="Full-time contract-to-hire role converting after 60 days.",
        )
        temp_to_perm = _make_job(
            source.id,
            title="Remote Temp-to-Perm API Integrator",
            description="Short temp-to-perm arrangement for internal engineering team.",
        )
        db_session.add_all([c2h_without_ft, c2h_with_ft, temp_to_perm])
        await db_session.flush()

        for candidate in (c2h_without_ft, c2h_with_ft, temp_to_perm):
            res = await EligibilityEvaluator.evaluate_job(db_session, candidate)
            assert res.passed is False
            assert res.lifecycle_status == JobLifecycleStatus.REJECTED
            assert res.engagement_model == EngagementModel.EMPLOYEE
            assert res.eligibility_status == EligibilityStatus.REJECT
            assert "CONTRACT_TO_HIRE" in res.rejection_rules

            score = compute_job_score(candidate, score_version=SCORE_VERSION_V2)
            assert score.disposition == Disposition.REJECT
            assert score.disposition != Disposition.PRIORITY

    async def test_t08_onsite_hybrid_and_travel_rejected(
        self,
        db_session: AsyncSession,
    ) -> None:
        source = _make_source()
        db_session.add(source)
        await db_session.flush()

        two_days_office = _make_job(
            source.id,
            title="Freelance Web Project (2 days/week in office)",
            description="Fixed-price project requiring 2 days/week in our Austin office.",
        )
        hybrid_enum = _make_job(
            source.id,
            title="Freelance Integration Contractor",
            description="Short-term 2-week freelance contract with defined deliverables.",
            remote_status=RemoteStatus.HYBRID,
        )
        travel_req = _make_job(
            source.id,
            title="Freelance Automation Consultant",
            description="3-week fixed-price automation project; 25% domestic travel required.",
        )
        db_session.add_all([two_days_office, hybrid_enum, travel_req])
        await db_session.flush()

        r1 = await EligibilityEvaluator.evaluate_job(db_session, two_days_office)
        assert r1.passed is False
        assert r1.lifecycle_status == JobLifecycleStatus.REJECTED
        assert "ONSITE_REQUIRED" in r1.rejection_rules

        r2 = await EligibilityEvaluator.evaluate_job(db_session, hybrid_enum)
        assert r2.passed is False
        assert r2.lifecycle_status == JobLifecycleStatus.REJECTED
        assert "HYBRID_REQUIRED" in r2.rejection_rules

        r3 = await EligibilityEvaluator.evaluate_job(db_session, travel_req)
        assert r3.passed is False
        assert r3.lifecycle_status == JobLifecycleStatus.REJECTED
        assert "TRAVEL_REQUIRED" in r3.rejection_rules

    def test_t09_unknown_duration_capped_at_review_never_priority(self) -> None:
        source_id = uuid.uuid4()
        cap = _make_l1_capability("Webhook & API Integration")
        job = _make_job(
            source_id,
            title="Remote Fixed-Price Webhook Integration Project",
            description=(
                "Remote fixed-price freelance project with defined deliverables: build "
                "signed webhook ingestion, retries, and tests."
            ),
            remote_status=RemoteStatus.REMOTE,
            engagement_type=EngagementType.PROJECT,
            engagement_model=EngagementModel.FREELANCE_PROJECT,
            delivery_mode=DeliveryMode.REMOTE,
            scope_type=ScopeType.DEFINED_DELIVERABLES,
            duration_bucket=DurationBucket.UNKNOWN,
            eligibility_status=EligibilityStatus.REVIEW,
            duration_min_days=None,
            duration_max_days=None,
            contact_status=ContactStatus.GMAIL_READY,
        )
        analysis = _make_v1_analysis(
            job,
            cap.id,
            min_days=None,
            max_days=None,
        )
        ev1 = JobEvidence(
            job_id=job.id,
            evidence_type="contract_type",
            field_name="engagement_model",
            quoted_text="Remote Fixed-Price Webhook Integration Project",
            source_url=job.canonical_url,
        )
        ev2 = JobEvidence(
            job_id=job.id,
            evidence_type="demand_signal",
            field_name="deliverables",
            quoted_text="defined deliverables",
            source_url=job.canonical_url,
        )

        score_v1 = compute_job_score(
            job,
            analysis=analysis,
            evidences=[ev1, ev2],
            capabilities=[cap],
            score_version=SCORE_VERSION,
        )
        score_v2 = compute_job_score(
            job,
            analysis=analysis,
            evidences=[ev1, ev2],
            capabilities=[cap],
            score_version=SCORE_VERSION_V2,
        )
        assert score_v1.total_score >= Decimal("80.00")
        assert score_v1.disposition == Disposition.REVIEW
        assert "DURATION_UNKNOWN" in score_v1.reason_json["review_cap_reasons"]

        assert score_v2.total_score >= Decimal("80.00")
        assert score_v2.disposition == Disposition.REVIEW
        assert "DURATION_UNKNOWN" in score_v2.reason_json["review_cap_reasons"]

    async def test_t10_unknown_budget_not_rejected_solely_for_unknown_budget(
        self,
        db_session: AsyncSession,
    ) -> None:
        source = _make_source()
        db_session.add(source)
        await db_session.flush()

        job = _make_job(
            source.id,
            title="Remote Fixed-Price Automation Project (2 weeks)",
            description=(
                "Remote 2-week freelance project with defined deliverables: build an "
                "automated data sync pipeline and tests."
            ),
            budget_status=BudgetStatus.UNKNOWN,
            budget_min=None,
            budget_max=None,
            budget_currency=None,
        )
        db_session.add(job)
        await db_session.flush()

        eval_res = await EligibilityEvaluator.evaluate_job(db_session, job)
        assert eval_res.passed is True
        assert eval_res.budget_status == BudgetStatus.UNKNOWN
        assert eval_res.eligibility_status == EligibilityStatus.ELIGIBLE

        cap = _make_l1_capability("Automation Pipeline")
        analysis = _make_v1_analysis(
            job,
            cap.id,
            min_days=7,
            max_days=14,
            budget_status="unknown",
            budget_min=None,
            budget_max=None,
            budget_currency=None,
        )
        ev1 = JobEvidence(
            job_id=job.id,
            evidence_type="contract_type",
            field_name="engagement_model",
            quoted_text="Remote Fixed-Price Automation Project",
            source_url=job.canonical_url,
        )
        ev2 = JobEvidence(
            job_id=job.id,
            evidence_type="demand_signal",
            field_name="deliverables",
            quoted_text="defined deliverables",
            source_url=job.canonical_url,
        )
        score = compute_job_score(
            job,
            analysis=analysis,
            evidences=[ev1, ev2],
            capabilities=[cap],
            score_version=SCORE_VERSION_V2,
        )
        assert score.budget_score == BUDGET_UNKNOWN_NEUTRAL_SCORE
        assert score.disposition == Disposition.PRIORITY

    async def test_t11_remote_without_freelance_evidence_never_accepted_as_freelance_or_priority(
        self,
        db_session: AsyncSession,
    ) -> None:
        source = _make_source()
        db_session.add(source)
        await db_session.flush()

        job = _make_job(
            source.id,
            title="Remote Backend Developer",
            description="Work 100% remotely building cloud services and APIs.",
            budget_min=Decimal("3000.00"),
            budget_max=Decimal("5000.00"),
        )
        db_session.add(job)
        await db_session.flush()

        eval_res = await EligibilityEvaluator.evaluate_job(db_session, job)
        assert eval_res.delivery_mode == DeliveryMode.REMOTE
        assert eval_res.engagement_model == EngagementModel.UNKNOWN
        assert eval_res.eligibility_status == EligibilityStatus.REVIEW

        cap = _make_l1_capability("Backend APIs")
        analysis = _make_v1_analysis(
            job,
            cap.id,
            engagement_type="unknown",
            remote_status="remote",
            min_days=14,
            max_days=28,
        )
        score = compute_job_score(
            job,
            analysis=analysis,
            capabilities=[cap],
            score_version=SCORE_VERSION_V2,
        )
        assert score.reason_json["confirmed_freelance"] is False
        assert score.delivery_fit_score == Decimal("3.00")  # duration only; 0 for remote/engagement
        assert score.disposition != Disposition.PRIORITY
        assert "ENGAGEMENT_MODEL_UNCONFIRMED" in score.reason_json["review_cap_reasons"]

    async def test_t12_negated_full_time_not_false_rejected(
        self,
        db_session: AsyncSession,
    ) -> None:
        source = _make_source()
        db_session.add(source)
        await db_session.flush()

        job = _make_job(
            source.id,
            title="Fixed-Price Python Webhook Project",
            description=(
                "This is not a full-time role. It is a 2-week remote freelance project "
                "with defined deliverables and no permanent employment."
            ),
        )
        db_session.add(job)
        await db_session.flush()

        res = await EligibilityEvaluator.evaluate_job(db_session, job)
        assert res.passed is True
        assert res.lifecycle_status == JobLifecycleStatus.PREFILTERED
        assert res.engagement_model == EngagementModel.FREELANCE_PROJECT
        assert res.eligibility_status == EligibilityStatus.ELIGIBLE
        assert res.rejection_rules == []


class TestCriticalRegressionT13ToT18QueuePolicySources:
    """T13-T18 regression checks for queue ranking, outreach policy, Upwork & source governance."""

    async def test_t13_active_demand_ranks_ahead_of_comparable_potential_demand(
        self,
        db_session: AsyncSession,
    ) -> None:
        source = _make_source()
        db_session.add(source)
        await db_session.flush()

        fixed_ts = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
        potential_job = _make_job(
            source.id,
            title="Potential Freelance Integration Need",
            description="Short-term freelance project.",
            demand_type=DemandType.POTENTIAL,
            lifecycle_status=JobLifecycleStatus.QUALIFIED,
        )
        active_job = _make_job(
            source.id,
            title="Active Freelance Integration Need",
            description="Short-term freelance project.",
            demand_type=DemandType.ACTIVE,
            lifecycle_status=JobLifecycleStatus.QUALIFIED,
        )
        db_session.add_all([potential_job, active_job])
        await db_session.flush()

        pq_potential = PriorityQueueItem(
            job_id=potential_job.id,
            priority_rank=1,
            score_snapshot=Decimal("88.00"),
            evidence_confidence=Decimal("0.900"),
            freshness_at=fixed_ts,
            status="QUEUED",
        )
        pq_active = PriorityQueueItem(
            job_id=active_job.id,
            priority_rank=2,
            score_snapshot=Decimal("88.00"),
            evidence_confidence=Decimal("0.900"),
            freshness_at=fixed_ts,
            status="QUEUED",
        )
        db_session.add_all([pq_potential, pq_active])
        await db_session.flush()

        reranked = await PriorityQueueService.rerank_queue(db_session)
        assert [item.job_id for item in reranked] == [active_job.id, potential_job.id]
        assert pq_active.priority_rank == 1
        assert pq_potential.priority_rank == 2

    async def test_t14_platform_only_contact_never_triggers_gmail_outreach(
        self,
        db_session: AsyncSession,
        test_settings: Settings,
    ) -> None:
        source = _make_source()
        db_session.add(source)
        await db_session.flush()

        job = _make_job(
            source.id,
            title="Remote Fixed-Price Python Project",
            description="2-week fixed-price freelance project with defined deliverables.",
            remote_status=RemoteStatus.REMOTE,
            engagement_type=EngagementType.PROJECT,
            engagement_model=EngagementModel.FREELANCE_PROJECT,
            delivery_mode=DeliveryMode.REMOTE,
            duration_bucket=DurationBucket.SHORT_1_8_WEEKS,
            eligibility_status=EligibilityStatus.ELIGIBLE,
            duration_min_days=7,
            duration_max_days=14,
            contact_status=ContactStatus.PLATFORM_ONLY,
            lifecycle_status=JobLifecycleStatus.CONTACT_READY,
        )
        db_session.add(job)
        await db_session.flush()

        contact = Contact(
            id=uuid.uuid4(),
            job_id=job.id,
            email_address=None,
            email_normalized=None,
            contact_type="platform",
            contact_status=ContactStatus.PLATFORM_ONLY,
            evidence_url=job.canonical_url,
            evidence_text="Platform messaging only.",
            verification_method="platform_only_fallback",
        )
        db_session.add(contact)
        await db_session.flush()

        subject = "Clarifying scope for Python integration project"
        body = "Hi there, could you share API docs for the 2-week integration project?"
        draft = OutreachMessage(
            id=uuid.uuid4(),
            job_id=job.id,
            contact_id=contact.id,
            provider="gmail",
            language="en",
            subject=subject,
            body_text=body,
            draft_status=DraftStatus.APPROVED,
            sending_mode_at_creation=OutreachMode.APPROVAL,
            approval_status="APPROVED",
            approval_version_hash=compute_approval_version_hash(subject, body, None),
            evidence_ids_json=[],
        )
        db_session.add(draft)
        await db_session.flush()

        active_settings = test_settings.model_copy(
            update={
                "outreach_mode": "approval",
                "gmail_mcp_allow_send": True,
                "outreach_global_pause": False,
                "gmail_sender_email": "operator@example.org",
            }
        )
        evaluation = await OutreachPolicyGate.evaluate(
            db_session,
            draft=draft,
            job=job,
            contact=contact,
            source=source,
            settings=active_settings,
            db_map={"outreach_mode": "approval", "outreach_global_pause": False},
        )
        assert evaluation.allowed is False
        check_map = {c.gate_key: c.passed for c in evaluation.checks}
        assert check_map["mode_not_shadow"] is True
        assert check_map["gmail_allow_send"] is True
        assert check_map["outreach_global_pause"] is True
        assert check_map["source_approved"] is True
        assert check_map["contact_gmail_ready"] is False

    async def test_t15_upwork_automated_scraping_permanently_disabled(
        self,
        db_session: AsyncSession,
        _stub_public_dns: None,
    ) -> None:
        upwork = await SourceService.create_source(
            db_session,
            name="Upwork Marketplace",
            source_type=SourceType.PROJECT_MARKETPLACE,
            base_url="https://www.upwork.com/ab/feed/jobs/rss",
            access_method=AccessMethod.RSS,
        )
        assert upwork.policy_status == PolicyStatus.BLOCKED
        assert upwork.enabled is False

        with pytest.raises(PolicyViolationError):
            await approve_source(
                db_session,
                upwork,
                policy_evidence_url="https://www.upwork.com/legal",
                actor_id="operator",
            )

        with pytest.raises(PolicyViolationError):
            assert_source_scannable(upwork)

        # Even if a DB row were tampered to APPROVED/enabled=True, scheduler still filters it out.
        upwork.policy_status = PolicyStatus.APPROVED
        upwork.enabled = True
        await db_session.flush()
        due = await SchedulerService.select_due_sources(db_session)
        assert all(s.id != upwork.id for s in due)

    async def test_t16_unapproved_source_cannot_be_scanned(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
        db_session: AsyncSession,
        _stub_public_dns: None,
    ) -> None:
        for status_val in (
            PolicyStatus.PENDING_REVIEW,
            PolicyStatus.REVIEW_DUE,
            PolicyStatus.BLOCKED,
        ):
            src = _make_source(
                name=f"Unapproved {status_val.value}",
                base_url=f"https://{status_val.value.lower()}.example.org/feed",
                policy_status=status_val,
                enabled=False,
            )
            db_session.add(src)
            await db_session.flush()

            with pytest.raises(PolicyViolationError):
                assert_source_scannable(src)
            with pytest.raises(PolicyViolationError):
                build_adapter_for_source(src)

            await db_session.commit()
            resp = await client.post(
                f"/api/v1/sources/{src.id}/scan",
                headers=auth_headers,
            )
            assert resp.status_code == 403

    async def test_t17_rss_url_alone_does_not_auto_approve_source(
        self,
        db_session: AsyncSession,
        _stub_public_dns: None,
    ) -> None:
        src = await SourceService.create_source(
            db_session,
            name="Unreviewed RSS Feed",
            source_type=SourceType.SHORT_TERM_CONTRACT_BOARD,
            base_url="https://contracts.example.org/projects.rss",
            access_method=AccessMethod.RSS,
            policy_evidence_url="https://contracts.example.org/terms",
        )
        assert src.policy_status == PolicyStatus.PENDING_REVIEW
        assert src.enabled is False

    def test_t18_high_raw_volume_low_qualified_yield_never_scans_faster(self) -> None:
        calc = AdaptiveScheduleCalculator()
        noisy_res = calc.calculate(
            3600,
            SourceSignalMetrics(
                records_seen=500,
                qualified_count=5,
                noise_count=450,
                error_count=0,
                total_runs=5,
            ),
        )
        assert noisy_res.new_interval_seconds == 5400
        assert noisy_res.new_interval_seconds > 3600

        zero_yield_res = calc.calculate(
            3600,
            SourceSignalMetrics(
                records_seen=200,
                qualified_count=0,
                noise_count=0,
                error_count=0,
                total_runs=4,
            ),
        )
        assert zero_yield_res.new_interval_seconds == 4500
        assert zero_yield_res.new_interval_seconds > 3600


class TestV11ContractsShadowActiveSourcesAndApi:
    """Additional v1.1 contract, worker, seed, contact policy, and API tests."""

    async def test_batch_processor_v2_shadow_vs_active_job_mutation(
        self,
        db_session: AsyncSession,
    ) -> None:
        source = _make_source()
        db_session.add(source)
        await db_session.flush()

        shadow_job = _make_job(
            source.id,
            title="Shadow v2 Project",
            description="Remote fixed-price Python project (2 weeks) with deliverables.",
            lifecycle_status=JobLifecycleStatus.PREFILTERED,
        )
        active_job = _make_job(
            source.id,
            title="Active v2 Project",
            description="Remote fixed-price Python project (2 weeks) with deliverables.",
            lifecycle_status=JobLifecycleStatus.PREFILTERED,
        )
        db_session.add_all([shadow_job, active_job])
        await db_session.flush()

        cap = _make_l1_capability()
        db_session.add(cap)
        await db_session.flush()

        mock_client = MockGeminiClient(
            handler=lambda req: {
                "schema_version": OUTPUT_SCHEMA_VERSION_V2,
                "results": [
                    _v2_result_payload(jid, str(cap.id))
                    for jid in _extract_batch_job_ids(req.user_content)
                ],
            }
        )
        processor = BatchAnalysisProcessor(mock_client, schema_version="v2")

        shadow_res = await processor.process_batch_once(
            db_session,
            [
                JobAnalysisInputItem(
                    job_id=shadow_job.id,
                    source_id=source.id,
                    title=shadow_job.title,
                    description=shadow_job.description,
                )
            ],
            capabilities=[cap],
            shadow_mode=True,
        )
        assert shadow_res.succeeded_ids == [shadow_job.id]

        shadow_analysis = (
            await db_session.execute(
                select(JobAnalysis).where(JobAnalysis.job_id == shadow_job.id)
            )
        ).scalar_one()
        assert shadow_analysis.status == "SHADOW"
        assert shadow_analysis.schema_version == OUTPUT_SCHEMA_VERSION_V2
        await db_session.refresh(shadow_job)
        assert shadow_job.lifecycle_status == JobLifecycleStatus.PREFILTERED
        assert shadow_job.engagement_model == EngagementModel.UNKNOWN

        active_res = await processor.process_batch_once(
            db_session,
            [
                JobAnalysisInputItem(
                    job_id=active_job.id,
                    source_id=source.id,
                    title=active_job.title,
                    description=active_job.description,
                )
            ],
            capabilities=[cap],
            shadow_mode=False,
        )
        assert active_res.succeeded_ids == [active_job.id]

        active_analysis = (
            await db_session.execute(
                select(JobAnalysis).where(JobAnalysis.job_id == active_job.id)
            )
        ).scalar_one()
        assert active_analysis.status == "COMPLETED"
        assert active_analysis.schema_version == OUTPUT_SCHEMA_VERSION_V2
        await db_session.refresh(active_job)
        assert active_job.lifecycle_status == JobLifecycleStatus.ANALYZED
        assert active_job.engagement_model == EngagementModel.FREELANCE_PROJECT
        assert active_job.employment_term == EmploymentTerm.SHORT_TERM
        assert active_job.delivery_mode == DeliveryMode.REMOTE
        assert active_job.scope_type == ScopeType.DEFINED_DELIVERABLES
        assert active_job.duration_bucket == DurationBucket.SHORT_1_8_WEEKS
        assert active_job.classification_confidence == Decimal("0.930")
        assert (
            active_job.classification_reason
            == "Explicit fixed-price remote short-term project with deliverables."
        )

    async def test_worker_run_ai_batch_tick_shadow_and_active_modes(
        self,
        db_session: AsyncSession,
        test_settings: Settings,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        source = _make_source()
        db_session.add(source)
        await db_session.flush()

        cap = (
            await db_session.execute(
                select(Capability)
                .where(
                    Capability.active.is_(True),
                    Capability.level == CapabilityLevel.L1_PROVEN,
                )
                .limit(1)
            )
        ).scalar_one()
        cap_id = str(cap.id)

        def _handler(req: Any) -> dict[str, Any]:
            jids = _extract_batch_job_ids(req.user_content)
            if "job-analysis-output.v2" in req.user_content:
                return {
                    "schema_version": OUTPUT_SCHEMA_VERSION_V2,
                    "results": [_v2_result_payload(jid, cap_id) for jid in jids],
                }
            return {
                "schema_version": OUTPUT_SCHEMA_VERSION,
                "results": [_v1_result_payload(jid, cap_id) for jid in jids],
            }

        mock_client = MockGeminiClient(handler=_handler)
        monkeypatch.setattr(worker_main, "GoogleGenAIClient", lambda settings=None: mock_client)

        # 1. Shadow mode: runs primary v1 + shadow v2 without mutating v2 columns from shadow batch.
        shadow_job = _make_job(
            source.id,
            title="Remote Fixed-Price Python Integration",
            description="2-week fixed-price freelance project with defined deliverables.",
            remote_status=RemoteStatus.REMOTE,
            engagement_type=EngagementType.PROJECT,
            lifecycle_status=JobLifecycleStatus.PREFILTERED,
        )
        db_session.add(shadow_job)
        await db_session.commit()

        shadow_cfg = test_settings.model_copy(
            update={
                "gemini_api_key": "test-gemini-shadow-key-0001",
                "classifier_v2_mode": "shadow",
            }
        )
        res_shadow = await run_ai_batch_tick({"settings": shadow_cfg})
        assert res_shadow == {"status": "ok", "succeeded": 1, "ai_failed": 0}

        factory = get_session_factory()
        async with factory() as verify_session:
            analyses = list(
                (
                    await verify_session.execute(
                        select(JobAnalysis).where(JobAnalysis.job_id == shadow_job.id)
                    )
                )
                .scalars()
                .all()
            )
            by_schema = {a.schema_version: a for a in analyses}
            assert OUTPUT_SCHEMA_VERSION in by_schema
            assert OUTPUT_SCHEMA_VERSION_V2 in by_schema
            assert by_schema[OUTPUT_SCHEMA_VERSION].status == "COMPLETED"
            assert by_schema[OUTPUT_SCHEMA_VERSION_V2].status == "SHADOW"

            score_row = (
                await verify_session.execute(
                    select(JobScore).where(JobScore.job_id == shadow_job.id)
                )
            ).scalar_one()
            assert score_row.score_version == SCORE_VERSION
            assert score_row.reason_json["v2_shadow"]["shadow"] is True
            assert score_row.reason_json["v2_shadow"]["score_version"] == SCORE_VERSION_V2

            refreshed_shadow = await verify_session.get(Job, shadow_job.id)
            assert refreshed_shadow is not None
            assert refreshed_shadow.lifecycle_status == JobLifecycleStatus.QUALIFIED
            assert refreshed_shadow.engagement_model == EngagementModel.UNKNOWN

        # 2. Active mode: runs primary v2, updates Job v2 fields, and scores with score-rubric.v2.
        async with factory() as seed_active:
            active_job = _make_job(
                source.id,
                title="Remote Fixed-Price Python API Connector",
                description=(
                    "2-week fixed-price freelance project with defined deliverables: "
                    "build Python API connector, automated tests, and deployment documentation."
                ),
                remote_status=RemoteStatus.REMOTE,
                engagement_type=EngagementType.PROJECT,
                engagement_model=EngagementModel.FREELANCE_PROJECT,
                delivery_mode=DeliveryMode.REMOTE,
                duration_bucket=DurationBucket.SHORT_1_8_WEEKS,
                eligibility_status=EligibilityStatus.ELIGIBLE,
                duration_min_days=5,
                duration_max_days=14,
                lifecycle_status=JobLifecycleStatus.PREFILTERED,
            )
            seed_active.add(active_job)
            await seed_active.commit()
            active_job_id = active_job.id

        active_cfg = test_settings.model_copy(
            update={
                "gemini_api_key": "test-gemini-active-key-0001",
                "classifier_v2_mode": "active",
            }
        )
        res_active = await run_ai_batch_tick({"settings": active_cfg})
        assert res_active == {"status": "ok", "succeeded": 1, "ai_failed": 0}

        async with factory() as verify_session:
            active_analyses = list(
                (
                    await verify_session.execute(
                        select(JobAnalysis).where(JobAnalysis.job_id == active_job_id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(active_analyses) == 1
            assert active_analyses[0].schema_version == OUTPUT_SCHEMA_VERSION_V2
            assert active_analyses[0].status == "COMPLETED"

            active_score = (
                await verify_session.execute(
                    select(JobScore).where(JobScore.job_id == active_job_id)
                )
            ).scalar_one()
            assert active_score.score_version == SCORE_VERSION_V2
            assert active_score.disposition == Disposition.PRIORITY

            refreshed_active = await verify_session.get(Job, active_job_id)
            assert refreshed_active is not None
            assert refreshed_active.engagement_model == EngagementModel.FREELANCE_PROJECT
            assert refreshed_active.duration_bucket == DurationBucket.SHORT_1_8_WEEKS
            assert refreshed_active.eligibility_status == EligibilityStatus.ELIGIBLE

    async def test_seed_project_first_sources_registers_pending_review_disabled(
        self,
        db_session: AsyncSession,
    ) -> None:
        created_first = await seed_project_first_sources(db_session)
        assert created_first == 4

        created_second = await seed_project_first_sources(db_session)
        assert created_second == 0

        rows = list((await db_session.execute(select(Source))).scalars().all())
        by_name = {s.name: s for s in rows}
        for expected_name in ("PeoplePerHour", "freelancermap", "Workana", "Guru"):
            assert expected_name in by_name
            src = by_name[expected_name]
            assert src.policy_status == PolicyStatus.PENDING_REVIEW
            assert src.enabled is False

    async def test_peopleperhour_and_freelancermap_public_web_adapters_parse_and_resolve(
        self,
        _stub_public_dns: None,
    ) -> None:
        from backend.integrations.source_adapters.freelancermap import (
            FreelancermapAdapter,
            parse_freelancermap_listing_html,
        )
        from backend.integrations.source_adapters.peopleperhour import (
            PeoplePerHourAdapter,
            parse_peopleperhour_listing_html,
        )

        pph_html = (
            '<ul><li class="list__item-1">'
            '<div class="card__price-1"><span class="title-nano">$350</span></div>'
            '<h6 class="item__title-1"><a class="item__url-1" '
            'href="https://www.peopleperhour.com/freelance-jobs/technology-programming/api-sync-4534874">'
            "Build Python API Sync Script</a></h6>"
            '<p class="item__desc-1">Need a 1-week FastAPI webhook integration.</p>'
            '<div class="card__footer-left-1"><span>3 hours ago</span><span>12 proposals</span><span>Remote</span></div>'
            "</li></ul>"
        )
        pph_rows = parse_peopleperhour_listing_html(
            pph_html,
            base_url="https://www.peopleperhour.com/freelance-jobs/technology-programming",
        )
        assert len(pph_rows) == 1
        pph_adapter = PeoplePerHourAdapter()
        pph_dto = pph_adapter.normalize(pph_rows[0])
        assert pph_dto.source_key == "pph-4534874"
        assert pph_dto.metadata["budget_min"] == 350.0
        assert pph_dto.metadata["budget_currency"] == "USD"
        assert pph_dto.metadata["platform_messaging_only"] is True
        await pph_adapter.close()

        fmap_html = (
            '<div class="project-card"><div class="project-info">'
            '<div class="project-card-company"><span>Acme GmbH</span></div>'
            '<a data-id="project-card-title" href="/project/fastapi-bot-3086932">FastAPI Automation Bot</a>'
            '<div data-testid="city"><span>Berlin, Germany</span></div>'
            '<div data-testid="remoteInPercent"><span>100% Remote</span></div>'
            '<div data-testid="type"><span>Freelance</span></div>'
            '<div data-testid="duration"><span>3 weeks</span></div>'
            "</div></div>"
        )
        fmap_rows = parse_freelancermap_listing_html(
            fmap_html,
            base_url="https://www.freelancermap.com/projects",
        )
        assert len(fmap_rows) == 1
        fmap_adapter = FreelancermapAdapter()
        fmap_dto = fmap_adapter.normalize(fmap_rows[0])
        assert fmap_dto.source_key == "fmap-3086932"
        assert fmap_dto.source_url == "https://www.freelancermap.com/project/fastapi-bot-3086932"
        assert "100% Remote" in fmap_dto.description
        assert "3 weeks" in fmap_dto.description
        await fmap_adapter.close()

        pph_src = _make_source(
            name="PeoplePerHour",
            source_type=SourceType.PROJECT_MARKETPLACE,
            base_url="https://www.peopleperhour.com/freelance-jobs/technology-programming",
            access_method=AccessMethod.PUBLIC_WEB_APPROVED,
            policy_status=PolicyStatus.APPROVED,
            enabled=True,
            config_json={"adapter": "peopleperhour", "platform_messaging_only": True},
        )
        fmap_src = _make_source(
            name="freelancermap",
            source_type=SourceType.SHORT_TERM_CONTRACT_BOARD,
            base_url="https://www.freelancermap.com/projects",
            access_method=AccessMethod.PUBLIC_WEB_APPROVED,
            policy_status=PolicyStatus.APPROVED,
            enabled=True,
            config_json={"adapter": "freelancermap"},
        )
        assert isinstance(build_adapter_for_source(pph_src), PeoplePerHourAdapter)
        assert isinstance(build_adapter_for_source(fmap_src), FreelancermapAdapter)

    async def test_workana_platform_messaging_only_forces_email_to_platform_only(
        self,
        db_session: AsyncSession,
        test_settings: Settings,
        _stub_public_dns: None,
    ) -> None:
        workana = await SourceService.create_source(
            db_session,
            name="Workana",
            source_type=SourceType.PROJECT_MARKETPLACE,
            base_url="https://www.workana.com/en/jobs",
            access_method=AccessMethod.AUTHORIZED_ALERT,
        )
        assert workana.config_json["platform_messaging_only"] is True
        await approve_source(
            db_session,
            workana,
            policy_evidence_url="https://www.workana.com/terms",
            actor_id="operator",
            enable=True,
        )

        job = _make_job(
            workana.id,
            title="Fixed-Price Landing Page Project",
            description=(
                "2-week remote fixed-price project. Contact client@example.org for specs."
            ),
            remote_status=RemoteStatus.REMOTE,
            engagement_type=EngagementType.PROJECT,
            engagement_model=EngagementModel.FREELANCE_PROJECT,
            delivery_mode=DeliveryMode.REMOTE,
            duration_bucket=DurationBucket.SHORT_1_8_WEEKS,
            eligibility_status=EligibilityStatus.ELIGIBLE,
            duration_min_days=7,
            duration_max_days=14,
            lifecycle_status=JobLifecycleStatus.DEEP_ANALYZED,
        )
        db_session.add(job)
        await db_session.flush()

        raw = RawRecord(
            source_id=workana.id,
            external_id="wk-1",
            source_url=job.canonical_url,
            retrieved_at=datetime.now(timezone.utc),
            payload_json={"description": "Contact client@example.org"},
            payload_text="Contact client@example.org",
            content_hash="a" * 64,
        )
        db_session.add(raw)
        await db_session.flush()

        contacts = await ContactService.discover_and_persist_contacts(
            db_session,
            job,
            source=workana,
            raw_records=[raw],
            mx_resolver=lambda dom: [f"mx.{dom}"],
        )
        assert len(contacts) == 1
        assert contacts[0].email_normalized == "client@example.org"
        assert contacts[0].contact_status == ContactStatus.PLATFORM_ONLY
        assert contacts[0].verification_method == "platform_messaging_only_policy"
        assert job.contact_status == ContactStatus.PLATFORM_ONLY

    async def test_import_alert_and_jobs_v2_filters_api(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
        db_session: AsyncSession,
        _stub_public_dns: None,
    ) -> None:
        source = _make_source(
            name="freelancermap",
            source_type=SourceType.SHORT_TERM_CONTRACT_BOARD,
            base_url="https://www.freelancermap.com/projects",
            access_method=AccessMethod.AUTHORIZED_ALERT,
            config_json={"adapter": "authorized_alert"},
        )
        db_session.add(source)
        await db_session.commit()

        import_resp = await client.post(
            f"/api/v1/sources/{source.id}/import-alert",
            headers=auth_headers,
            json={
                "alert_name": "Python & Next.js Freelance Alerts",
                "items": [
                    {
                        "id": "fm-101",
                        "url": "https://www.freelancermap.com/projects/fm-101",
                        "title": "Fixed-Price FastAPI Webhook Project",
                        "description": (
                            "Remote 2-week fixed-price freelance project with defined deliverables: "
                            "webhook endpoint, tests, docs."
                        ),
                        "location": "Germany",
                        "budget_min": 2000,
                        "budget_max": 3000,
                        "budget_currency": "EUR",
                    },
                    {
                        "id": "fm-102",
                        "url": "https://www.freelancermap.com/projects/fm-102",
                        "title": "Remote Full-Time Staff Engineer",
                        "description": (
                            "Full-time permanent employee position with annual salary and benefits."
                        ),
                        "location": "Germany",
                    },
                ],
            },
        )
        assert import_resp.status_code == 200
        run_data = import_resp.json()["data"]
        assert run_data["status"] == "SUCCESS"
        assert run_data["records_seen"] == 2
        assert run_data["records_created"] == 2

        raw_rows = list(
            (
                await db_session.execute(
                    select(RawRecord).where(RawRecord.source_id == source.id)
                )
            )
            .scalars()
            .all()
        )
        assert len(raw_rows) == 2

        eligible_resp = await client.get(
            "/api/v1/jobs",
            headers=auth_headers,
            params={
                "engagement_model": "FREELANCE_PROJECT",
                "eligibility_status": "ELIGIBLE",
                "duration_bucket": "SHORT_1_8_WEEKS",
            },
        )
        assert eligible_resp.status_code == 200
        eligible_items = eligible_resp.json()["data"]
        assert len(eligible_items) == 1
        assert eligible_items[0]["title"] == "Fixed-Price FastAPI Webhook Project"
        assert eligible_items[0]["engagement_model"] == "FREELANCE_PROJECT"
        assert eligible_items[0]["eligibility_status"] == "ELIGIBLE"
        assert eligible_items[0]["duration_bucket"] == "SHORT_1_8_WEEKS"

        rejected_resp = await client.get(
            "/api/v1/jobs",
            headers=auth_headers,
            params={
                "engagement_model": "EMPLOYEE",
                "eligibility_status": "REJECT",
            },
        )
        assert rejected_resp.status_code == 200
        rejected_items = rejected_resp.json()["data"]
        assert len(rejected_items) == 1
        assert rejected_items[0]["title"] == "Remote Full-Time Staff Engineer"
        assert rejected_items[0]["engagement_model"] == "EMPLOYEE"
        assert rejected_items[0]["eligibility_status"] == "REJECT"


class TestRound1AuditBlockerRegression:
    """Targeted regression tests for Round-1 audit blockers and rules edge cases."""

    async def test_workana_without_or_false_platform_messaging_only_blocks_outreach(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
        db_session: AsyncSession,
        test_settings: Settings,
        _stub_public_dns: None,
    ) -> None:
        # Simulate both a legacy Workana row missing the flag and an attempted False override.
        for idx, cfg in enumerate(({}, {"platform_messaging_only": False})):
            workana = _make_source(
                name=f"Workana {idx}" if idx else "Workana",
                source_type=SourceType.PROJECT_MARKETPLACE,
                base_url="https://www.workana.com/en/jobs",
                access_method=AccessMethod.AUTHORIZED_ALERT,
                policy_status=PolicyStatus.APPROVED,
                enabled=True,
                config_json=cfg,
            )
            db_session.add(workana)
            await db_session.flush()

            job = _make_job(
                workana.id,
                title=f"Workana Fixed-Price Integration {idx}",
                description=(
                    "2-week remote fixed-price freelance project with defined deliverables. "
                    "Contact client@example.org for details."
                ),
                remote_status=RemoteStatus.REMOTE,
                engagement_type=EngagementType.PROJECT,
                engagement_model=EngagementModel.FREELANCE_PROJECT,
                delivery_mode=DeliveryMode.REMOTE,
                scope_type=ScopeType.DEFINED_DELIVERABLES,
                duration_bucket=DurationBucket.SHORT_1_8_WEEKS,
                eligibility_status=EligibilityStatus.ELIGIBLE,
                duration_min_days=7,
                duration_max_days=14,
                lifecycle_status=JobLifecycleStatus.DEEP_ANALYZED,
            )
            db_session.add(job)
            await db_session.flush()

            raw = RawRecord(
                source_id=workana.id,
                external_id=f"wk-reg-{idx}",
                source_url=job.canonical_url,
                retrieved_at=datetime.now(timezone.utc),
                payload_json={"description": "Contact client@example.org"},
                payload_text="Contact client@example.org",
                content_hash=f"{idx}" * 64,
            )
            db_session.add(raw)
            await db_session.flush()

            contacts = await ContactService.discover_and_persist_contacts(
                db_session,
                job,
                source=workana,
                raw_records=[raw],
                mx_resolver=lambda dom: [f"mx.{dom}"],
            )
            assert len(contacts) == 1
            contact = contacts[0]
            assert contact.email_normalized == "client@example.org"
            assert contact.contact_status == ContactStatus.PLATFORM_ONLY
            assert contact.verification_method == "platform_messaging_only_policy"
            assert job.contact_status == ContactStatus.PLATFORM_ONLY

            subject = "Clarifying API integration scope"
            body = "Hi, could you share the API endpoint docs for this 2-week project?"
            draft = OutreachMessage(
                id=uuid.uuid4(),
                job_id=job.id,
                contact_id=contact.id,
                provider="gmail",
                language="en",
                subject=subject,
                body_text=body,
                draft_status=DraftStatus.APPROVED,
                sending_mode_at_creation=OutreachMode.APPROVAL,
                approval_status="APPROVED",
                approval_version_hash=compute_approval_version_hash(subject, body, None),
                evidence_ids_json=[],
            )
            db_session.add(draft)
            await db_session.flush()

            active_settings = test_settings.model_copy(
                update={
                    "outreach_mode": "approval",
                    "gmail_mcp_allow_send": True,
                    "outreach_global_pause": False,
                    "gmail_sender_email": "operator@example.org",
                }
            )
            evaluation = await OutreachPolicyGate.evaluate(
                db_session,
                draft=draft,
                job=job,
                contact=contact,
                source=workana,
                settings=active_settings,
                db_map={"outreach_mode": "approval", "outreach_global_pause": False},
            )
            assert evaluation.allowed is False
            check_map = {c.gate_key: c.passed for c in evaluation.checks}
            assert check_map["contact_gmail_ready"] is False

            await db_session.commit()

            draft_resp = await client.post(
                f"/api/v1/jobs/{job.id}/draft",
                headers=auth_headers,
                json={"language": "en"},
            )
            assert draft_resp.status_code == 403
            assert draft_resp.json()["error"]["code"] == "CONTACT_NOT_GMAIL_READY"

    @pytest.mark.parametrize(
        ("source_name", "base_url"),
        [
            ("Guru", "https://www.guru.com/d/jobs/"),
            ("PeoplePerHour", "https://www.peopleperhour.com/freelance-jobs"),
        ],
    )
    async def test_guru_and_peopleperhour_without_config_flag_default_to_platform_only(
        self,
        source_name: str,
        base_url: str,
        client: AsyncClient,
        auth_headers: dict[str, str],
        db_session: AsyncSession,
        test_settings: Settings,
        _stub_public_dns: None,
    ) -> None:
        source = _make_source(
            name=source_name,
            source_type=SourceType.PROJECT_MARKETPLACE,
            base_url=base_url,
            access_method=AccessMethod.AUTHORIZED_ALERT,
            policy_status=PolicyStatus.APPROVED,
            enabled=True,
            config_json={},
        )
        db_session.add(source)
        await db_session.flush()

        job = _make_job(
            source.id,
            title=f"{source_name} Fixed-Price Python Project",
            description=(
                "2-week remote fixed-price freelance project. "
                "Reach out to hiring@example.org with questions."
            ),
            remote_status=RemoteStatus.REMOTE,
            engagement_type=EngagementType.PROJECT,
            engagement_model=EngagementModel.FREELANCE_PROJECT,
            delivery_mode=DeliveryMode.REMOTE,
            scope_type=ScopeType.DEFINED_DELIVERABLES,
            duration_bucket=DurationBucket.SHORT_1_8_WEEKS,
            eligibility_status=EligibilityStatus.ELIGIBLE,
            duration_min_days=7,
            duration_max_days=14,
            lifecycle_status=JobLifecycleStatus.DEEP_ANALYZED,
        )
        db_session.add(job)
        await db_session.flush()

        raw = RawRecord(
            source_id=source.id,
            external_id=f"{source_name.lower()}-reg-1",
            source_url=job.canonical_url,
            retrieved_at=datetime.now(timezone.utc),
            payload_json={"description": "Reach out to hiring@example.org"},
            payload_text="Reach out to hiring@example.org",
            content_hash="b" * 64,
        )
        db_session.add(raw)
        await db_session.flush()

        contacts = await ContactService.discover_and_persist_contacts(
            db_session,
            job,
            source=source,
            raw_records=[raw],
            mx_resolver=lambda dom: [f"mx.{dom}"],
        )
        assert len(contacts) == 1
        contact = contacts[0]
        assert contact.email_normalized == "hiring@example.org"
        assert contact.contact_status == ContactStatus.PLATFORM_ONLY
        assert contact.verification_method == "platform_messaging_only_policy"
        assert job.contact_status == ContactStatus.PLATFORM_ONLY

        subject = "Clarifying project deliverables"
        body = "Hi, could you share technical constraints for this 2-week project?"
        draft = OutreachMessage(
            id=uuid.uuid4(),
            job_id=job.id,
            contact_id=contact.id,
            provider="gmail",
            language="en",
            subject=subject,
            body_text=body,
            draft_status=DraftStatus.APPROVED,
            sending_mode_at_creation=OutreachMode.APPROVAL,
            approval_status="APPROVED",
            approval_version_hash=compute_approval_version_hash(subject, body, None),
            evidence_ids_json=[],
        )
        db_session.add(draft)
        await db_session.flush()

        active_settings = test_settings.model_copy(
            update={
                "outreach_mode": "approval",
                "gmail_mcp_allow_send": True,
                "outreach_global_pause": False,
                "gmail_sender_email": "operator@example.org",
            }
        )
        evaluation = await OutreachPolicyGate.evaluate(
            db_session,
            draft=draft,
            job=job,
            contact=contact,
            source=source,
            settings=active_settings,
            db_map={"outreach_mode": "approval", "outreach_global_pause": False},
        )
        assert evaluation.allowed is False
        check_map = {c.gate_key: c.passed for c in evaluation.checks}
        assert check_map["contact_gmail_ready"] is False

        await db_session.commit()

        draft_resp = await client.post(
            f"/api/v1/jobs/{job.id}/draft",
            headers=auth_headers,
            json={"language": "en"},
        )
        assert draft_resp.status_code == 403
        assert draft_resp.json()["error"]["code"] == "CONTACT_NOT_GMAIL_READY"

    async def test_review_vietnamese_job_transitions_to_eligible_and_priority_via_v2_and_scorer(
        self,
        db_session: AsyncSession,
        test_settings: Settings,
    ) -> None:
        source = _make_source(name="Authorized Freelance Board")
        cap = _make_l1_capability("FastAPI & Webhook Integration")
        db_session.add_all([source, cap])
        await db_session.flush()

        job = _make_job(
            source.id,
            title="Tích hợp Webhook & FastAPI",
            description="Cần tìm người tích hợp Webhook & FastAPI trong 2 tuần, trả trọn gói, làm từ xa",
            country_code="VN",
            location_text="Vietnam",
            remote_status=RemoteStatus.UNKNOWN,
            engagement_type=EngagementType.UNKNOWN,
            budget_status=BudgetStatus.KNOWN,
            budget_min=Decimal("1500.00"),
            budget_max=Decimal("2500.00"),
            budget_currency="USD",
            contact_status=ContactStatus.GMAIL_READY,
            lifecycle_status=JobLifecycleStatus.DISCOVERED,
        )
        db_session.add(job)
        await db_session.flush()

        # 1. Deterministic pre-filter marks subtle non-English project as REVIEW (not REJECT).
        eval_res = await EligibilityEvaluator.evaluate_job(db_session, job)
        assert eval_res.passed is True
        assert eval_res.lifecycle_status == JobLifecycleStatus.PREFILTERED
        assert eval_res.eligibility_status == EligibilityStatus.REVIEW
        assert job.eligibility_status == EligibilityStatus.REVIEW

        # 2. Active v2 batch analysis extracts structured freelance taxonomy and flips ELIGIBLE.
        mock_client = MockGeminiClient(
            handler=lambda req: {
                "schema_version": OUTPUT_SCHEMA_VERSION_V2,
                "results": [
                    {
                        "job_id": jid,
                        "engagement_model": "freelance_project",
                        "employment_term": "one_off",
                        "delivery_mode": "remote",
                        "scope_type": "defined_deliverables",
                        "duration_bucket": "short_1_8_weeks",
                        "demand_type": "active",
                        "required_skills": [
                            {"name": "FastAPI", "importance": "required", "evidence_ids": []},
                            {"name": "Webhook", "importance": "required", "evidence_ids": []},
                        ],
                        "deliverables": [
                            "Webhook ingestion endpoint",
                            "FastAPI verification service",
                            "Automated integration tests",
                        ],
                        "ongoing_responsibilities": [],
                        "freelance_evidence": ["trả trọn gói", "trong 2 tuần"],
                        "employment_evidence": [],
                        "onsite_travel_evidence": [],
                        "location_evidence": ["làm từ xa"],
                        "duration": {"min_days": 10, "max_days": 14, "confidence": 0.9},
                        "budget": {"status": "known", "min": 1500.0, "max": 2500.0, "currency": "USD"},
                        "capability_matches": [
                            {"capability_id": str(cap.id), "fit": "strong", "reason": "Exact FastAPI fit"},
                            {"capability_id": str(cap.id), "fit": "strong", "reason": "Proven webhook delivery"},
                        ],
                        "risks": [],
                        "missing_information": [],
                        "classification_reason": "Vietnamese fixed-price remote 2-week FastAPI webhook project.",
                        "confidence": 0.92,
                        "evidence_ids": [],
                    }
                    for jid in _extract_batch_job_ids(req.user_content)
                ],
            }
        )
        processor = BatchAnalysisProcessor(mock_client, schema_version="v2")
        batch_res = await processor.process_batch_once(
            db_session,
            [
                JobAnalysisInputItem(
                    job_id=job.id,
                    source_id=source.id,
                    title=job.title,
                    description=job.description,
                )
            ],
            capabilities=[cap],
            shadow_mode=False,
        )
        assert batch_res.succeeded_ids == [job.id]

        await db_session.refresh(job)
        assert job.lifecycle_status == JobLifecycleStatus.ANALYZED
        assert job.engagement_model == EngagementModel.FREELANCE_PROJECT
        assert job.employment_term == EmploymentTerm.ONE_OFF
        assert job.delivery_mode == DeliveryMode.REMOTE
        assert job.scope_type == ScopeType.DEFINED_DELIVERABLES
        assert job.duration_bucket == DurationBucket.SHORT_1_8_WEEKS
        assert job.eligibility_status == EligibilityStatus.ELIGIBLE

        # 3. QualificationService with score-rubric.v2 keeps ELIGIBLE and qualifies as PRIORITY.
        active_settings = test_settings.model_copy(update={"classifier_v2_mode": "active"})
        score_row = await QualificationService.score_job(
            db_session,
            job,
            score_version=SCORE_VERSION_V2,
            settings=active_settings,
        )
        await db_session.refresh(job)
        assert job.eligibility_status == EligibilityStatus.ELIGIBLE
        assert job.lifecycle_status == JobLifecycleStatus.QUALIFIED
        assert score_row.score_version == "score-rubric.v2"
        assert score_row.disposition == Disposition.PRIORITY
        assert score_row.total_score >= Decimal("80.00")
        assert score_row.reason_json["review_cap_reasons"] == []

    def test_parse_alert_email_payload_skips_bad_links_and_preserves_scoped_snippet(self) -> None:
        html_single_with_bad = (
            "<html><body>"
            "<div class='project-card'>"
            "<a href='https://www.freelancermap.com/projects/123'>FastAPI Webhook Integration</a>"
            "<p>Budget: EUR 2,500 - 3,500</p>"
            "<p>Duration: 2 weeks</p>"
            "<p>Location: Germany (Remote)</p>"
            "<p>Deliverables: Signed webhook endpoint, unit tests</p>"
            "</div>"
            "<footer>"
            "<a href='http://127.0.0.1/unsub'>Unsubscribe here</a> | "
            "<a href='javascript:void(0)'>Manage settings</a>"
            "</footer>"
            "</body></html>"
        )
        items = parse_alert_email_payload(
            html_single_with_bad,
            base_url="https://www.freelancermap.com/projects",
            source_name="freelancermap",
            resolve_dns=False,
        )
        assert len(items) == 1
        assert items[0]["url"] == "https://www.freelancermap.com/projects/123"
        assert items[0]["title"] == "FastAPI Webhook Integration"
        assert items[0]["source_name"] == "freelancermap"
        assert items[0]["budget_min"] == 2500.0
        assert items[0]["budget_max"] == 3500.0
        assert items[0]["budget_currency"] == "EUR"
        assert items[0]["duration_text"] == "2 weeks"
        assert items[0]["location_text"] == "Germany (Remote)"
        assert items[0]["deliverables"] == ["Signed webhook endpoint", "unit tests"]
        assert "Signed webhook endpoint" in items[0]["description"]

        # Multi-item digest: each valid project receives its own scoped block without sibling bleed.
        html_digest = (
            "<ul>"
            "<li><a href='https://www.freelancermap.com/projects/123'>FastAPI Webhook Project</a>"
            " — Budget: EUR 2,500 - 3,500; Duration: 2 weeks; Location: Germany</li>"
            "<li><a href='https://www.freelancermap.com/projects/456'>Next.js Portal Build</a>"
            " — Budget: EUR 5,000 - 6,000; Duration: 4 weeks; Location: Austria</li>"
            "</ul>"
            "<p><a href='http://127.0.0.1/unsub'>Unsubscribe</a></p>"
        )
        digest_items = parse_alert_email_payload(
            html_digest,
            base_url="https://www.freelancermap.com/projects",
            resolve_dns=False,
        )
        assert len(digest_items) == 2
        assert digest_items[0]["url"] == "https://www.freelancermap.com/projects/123"
        assert digest_items[0]["budget_min"] == 2500.0
        assert "5,000" not in digest_items[0]["description"]
        assert digest_items[1]["url"] == "https://www.freelancermap.com/projects/456"
        assert digest_items[1]["budget_min"] == 5000.0
        assert "2,500" not in digest_items[1]["description"]

    async def test_import_alert_hardening_empty_422_rss_403_and_html_digest_200(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
        db_session: AsyncSession,
        _stub_public_dns: None,
    ) -> None:
        authorized_src = _make_source(
            name="freelancermap",
            source_type=SourceType.SHORT_TERM_CONTRACT_BOARD,
            base_url="https://www.freelancermap.com/projects",
            access_method=AccessMethod.AUTHORIZED_ALERT,
            policy_status=PolicyStatus.APPROVED,
            enabled=True,
            config_json={"adapter": "authorized_alert"},
        )
        rss_src = _make_source(
            name="Approved RSS Board",
            source_type=SourceType.SHORT_TERM_CONTRACT_BOARD,
            base_url="https://contracts.example.org/rss.xml",
            access_method=AccessMethod.RSS,
            policy_status=PolicyStatus.APPROVED,
            enabled=True,
            config_json={},
        )
        db_session.add_all([authorized_src, rss_src])
        await db_session.commit()

        # Empty object {} and empty list [] must be rejected with 422.
        empty_obj_resp = await client.post(
            f"/api/v1/sources/{authorized_src.id}/import-alert",
            headers=auth_headers,
            json={},
        )
        assert empty_obj_resp.status_code == 422

        empty_list_resp = await client.post(
            f"/api/v1/sources/{authorized_src.id}/import-alert",
            headers=auth_headers,
            json=[],
        )
        assert empty_list_resp.status_code == 422

        # AccessMethod.RSS source must be blocked with 403.
        rss_resp = await client.post(
            f"/api/v1/sources/{rss_src.id}/import-alert",
            headers=auth_headers,
            json={
                "items": [
                    {
                        "id": "rss-item-1",
                        "url": "https://contracts.example.org/projects/1",
                        "title": "Fixed-Price Python API Project",
                        "description": "2-week remote freelance project.",
                    }
                ]
            },
        )
        assert rss_resp.status_code == 403

        # AUTHORIZED_ALERT source succeeds (200) when HTML digest includes private/unsubscribe links.
        html_digest = (
            "<html><body>"
            "<div>"
            "<a href='https://www.freelancermap.com/projects/789'>Remote FastAPI Alert Project</a>"
            "<p>Remote 2-week fixed-price freelance project with defined deliverables. Budget: EUR 3,000 - 4,000</p>"
            "<p>Location: Germany</p>"
            "</div>"
            "<p><a href='http://127.0.0.1/unsub'>Unsubscribe</a></p>"
            "<p><a href='http://localhost/track?id=1'>Tracking pixel</a></p>"
            "</body></html>"
        )
        ok_resp = await client.post(
            f"/api/v1/sources/{authorized_src.id}/import-alert",
            headers=auth_headers,
            json={"payload": html_digest, "alert_name": "Daily Digest"},
        )
        assert ok_resp.status_code == 200
        run_data = ok_resp.json()["data"]
        assert run_data["status"] == "SUCCESS"
        assert run_data["records_seen"] == 1
        assert run_data["records_created"] == 1

    async def test_rules_edge_cases_hybrid_mobile_app_and_52_week_contract(
        self,
        db_session: AsyncSession,
    ) -> None:
        source = _make_source()
        db_session.add(source)
        await db_session.flush()

        # 1. "hybrid mobile app" with 100% remote must NOT be rejected as HYBRID_REQUIRED.
        hybrid_app_title = "Build a hybrid mobile app (React Native)"
        hybrid_app_desc = "2-week fixed-price freelance project, 100% remote with defined deliverables."
        remote_status, remote_quote = detect_remote_status(
            title=hybrid_app_title,
            description=hybrid_app_desc,
            location_text=None,
            current_status=RemoteStatus.UNKNOWN,
        )
        assert remote_status == RemoteStatus.REMOTE
        assert remote_quote == "100% remote"

        findings_app = detect_hard_reject_rules(
            title=hybrid_app_title,
            description=hybrid_app_desc,
            country_code=None,
            location_text=None,
            remote_status=remote_status,
            engagement_type=EngagementType.FREELANCE,
        )
        assert [f.rule_code for f in findings_app] == []

        v2_app = classify_v2_dimensions(
            title=hybrid_app_title,
            description=hybrid_app_desc,
            remote_status=remote_status,
            engagement_type=EngagementType.FREELANCE,
            hard_findings=findings_app,
        )
        assert v2_app.delivery_mode == DeliveryMode.REMOTE
        assert v2_app.engagement_model == EngagementModel.FREELANCE_PROJECT
        assert v2_app.duration_bucket == DurationBucket.SHORT_1_8_WEEKS
        assert v2_app.eligibility_status == EligibilityStatus.ELIGIBLE

        app_job = _make_job(
            source.id,
            title=hybrid_app_title,
            description=hybrid_app_desc,
        )
        db_session.add(app_job)
        await db_session.flush()
        eval_app = await EligibilityEvaluator.evaluate_job(db_session, app_job)
        assert eval_app.passed is True
        assert eval_app.eligibility_status == EligibilityStatus.ELIGIBLE
        assert eval_app.rejection_rules == []

        # 2. "52 week contract" must NOT be accepted as bounded freelance.
        long_contract_text = "52 week contract"
        assert has_freelance_evidence(long_contract_text) is None
        dur_bucket, min_d, max_d, dur_quote = classify_duration_bucket(
            title=long_contract_text,
            description=long_contract_text,
        )
        assert dur_bucket == DurationBucket.OVER_8_WEEKS
        assert min_d == 364
        assert max_d == 364
        assert dur_quote == "52 week"

        findings_long = detect_hard_reject_rules(
            title=long_contract_text,
            description=long_contract_text,
            country_code=None,
            location_text=None,
            remote_status=RemoteStatus.REMOTE,
            engagement_type=EngagementType.CONTRACT,
        )
        assert "DURATION_OVER_8_WEEKS" in [f.rule_code for f in findings_long]

        long_job = _make_job(
            source.id,
            title=long_contract_text,
            description="Remote 52 week contract building enterprise services.",
        )
        db_session.add(long_job)
        await db_session.flush()
        eval_long = await EligibilityEvaluator.evaluate_job(db_session, long_job)
        assert eval_long.passed is False
        assert eval_long.lifecycle_status == JobLifecycleStatus.REJECTED
        assert eval_long.eligibility_status == EligibilityStatus.REJECT
        assert eval_long.duration_bucket == DurationBucket.OVER_8_WEEKS
        assert eval_long.engagement_model == EngagementModel.UNKNOWN
        assert "DURATION_OVER_8_WEEKS" in eval_long.rejection_rules
