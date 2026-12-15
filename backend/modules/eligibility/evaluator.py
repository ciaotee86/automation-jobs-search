"""Eligibility pre-filter evaluator recording JobEvidence and audited lifecycle transitions."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.base import utc_now
from backend.db.models import Job, JobEvidence
from backend.db.models.enums import (
    BudgetStatus,
    DeliveryMode,
    DurationBucket,
    EligibilityStatus,
    EmploymentTerm,
    EngagementModel,
    EngagementType,
    JobLifecycleStatus,
    RemoteStatus,
    ScopeType,
)
from backend.modules.audit.service import record_audit_event
from backend.modules.eligibility.lifecycle import transition_job_lifecycle
from backend.modules.eligibility.rules import (
    classify_v2_dimensions,
    detect_engagement_type,
    detect_hard_reject_rules,
    detect_remote_status,
)
from backend.modules.normalization.normalizer import normalize_country_code


class EligibilityEvaluationResult(BaseModel):
    """Outcome of deterministic pre-filter evaluation for a Job."""

    job_id: uuid.UUID
    passed: bool
    lifecycle_status: JobLifecycleStatus
    country_code: str | None
    remote_status: RemoteStatus
    engagement_type: EngagementType
    budget_status: BudgetStatus
    rejection_rules: list[str]
    evidence_count: int
    engagement_model: EngagementModel = EngagementModel.UNKNOWN
    employment_term: EmploymentTerm = EmploymentTerm.UNKNOWN
    delivery_mode: DeliveryMode = DeliveryMode.UNKNOWN
    scope_type: ScopeType = ScopeType.UNKNOWN
    duration_bucket: DurationBucket = DurationBucket.UNKNOWN
    eligibility_status: EligibilityStatus = EligibilityStatus.REVIEW
    eligibility_reason_codes: list[str] = Field(default_factory=list)


class EligibilityEvaluator:
    """Applies deterministic eligibility rules before AI processing."""

    @staticmethod
    async def evaluate_job(
        session: AsyncSession,
        job: Job,
        *,
        raw_record_id: uuid.UUID | None = None,
        actor_id: str = "eligibility_prefilter",
        correlation_id: str | None = None,
    ) -> EligibilityEvaluationResult:
        """Evaluate a Job, persist JobEvidence spans, and transition lifecycle with AuditEvent."""
        now = utc_now()
        evidence_created = 0

        # Ensure missing country stays explicit None (UNKNOWN) unless explicit evidence exists.
        if job.country_code is None and job.location_text:
            resolved_cc = normalize_country_code(job.location_text)
            if resolved_cc is not None:
                job.country_code = resolved_cc

        # Ensure missing budget stays explicit BudgetStatus.UNKNOWN (never rejected).
        if job.budget_min is None and job.budget_max is None:
            if job.budget_status != BudgetStatus.NOT_APPLICABLE:
                job.budget_status = BudgetStatus.UNKNOWN
        else:
            job.budget_status = BudgetStatus.KNOWN

        remote_status, remote_quote = detect_remote_status(
            title=job.title,
            description=job.description,
            location_text=job.location_text,
            current_status=job.remote_status,
        )
        job.remote_status = remote_status

        engagement_type, engagement_quote = detect_engagement_type(
            title=job.title,
            description=job.description,
            current_type=job.engagement_type,
        )
        job.engagement_type = engagement_type

        if remote_quote is not None and remote_status == RemoteStatus.REMOTE:
            session.add(
                JobEvidence(
                    job_id=job.id,
                    raw_record_id=raw_record_id,
                    evidence_type="remote_requirement",
                    field_name="remote_status",
                    quoted_text=remote_quote,
                    source_url=job.canonical_url,
                    observed_at=now,
                )
            )
            evidence_created += 1

        if engagement_quote is not None and engagement_type != EngagementType.FULL_TIME:
            session.add(
                JobEvidence(
                    job_id=job.id,
                    raw_record_id=raw_record_id,
                    evidence_type="contract_type",
                    field_name="engagement_type",
                    quoted_text=engagement_quote,
                    source_url=job.canonical_url,
                    observed_at=now,
                )
            )
            evidence_created += 1

        findings = detect_hard_reject_rules(
            title=job.title,
            description=job.description,
            country_code=job.country_code,
            location_text=job.location_text,
            remote_status=job.remote_status,
            engagement_type=job.engagement_type,
            duration_min_days=job.duration_min_days,
            duration_max_days=job.duration_max_days,
        )

        v2 = classify_v2_dimensions(
            title=job.title,
            description=job.description,
            remote_status=job.remote_status,
            engagement_type=job.engagement_type,
            duration_min_days=job.duration_min_days,
            duration_max_days=job.duration_max_days,
            hard_findings=findings,
        )
        job.engagement_model = v2.engagement_model
        job.employment_term = v2.employment_term
        job.delivery_mode = v2.delivery_mode
        job.scope_type = v2.scope_type
        job.duration_bucket = v2.duration_bucket
        job.eligibility_status = v2.eligibility_status
        job.eligibility_reason_codes_json = list(v2.eligibility_reason_codes)
        job.classification_confidence = v2.classification_confidence
        job.classification_reason = v2.classification_reason
        if (
            job.duration_min_days is None
            and job.duration_max_days is None
            and v2.duration_min_days is not None
        ):
            job.duration_min_days = v2.duration_min_days
            job.duration_max_days = v2.duration_max_days

        if findings:
            rejection_rules: list[str] = []
            evidence_spans: list[dict[str, str]] = []
            for finding in findings:
                if finding.rule_code not in rejection_rules:
                    rejection_rules.append(finding.rule_code)
                evidence_spans.append(
                    {
                        "rule": finding.rule_code,
                        "field": finding.field_name,
                        "quoted_text": finding.quoted_text,
                    }
                )
                session.add(
                    JobEvidence(
                        job_id=job.id,
                        raw_record_id=raw_record_id,
                        evidence_type=finding.evidence_type,
                        field_name=finding.field_name,
                        quoted_text=finding.quoted_text,
                        source_url=job.canonical_url,
                        observed_at=now,
                    )
                )
                evidence_created += 1

            await session.flush()

            reason = f"Hard rejected by rules: {', '.join(rejection_rules)}"
            await transition_job_lifecycle(
                session,
                job,
                JobLifecycleStatus.REJECTED,
                actor_type="SYSTEM",
                actor_id=actor_id,
                reason=reason,
                correlation_id=correlation_id,
                extra_after={
                    "rejection_rules": rejection_rules,
                    "evidence_spans": evidence_spans,
                    "engagement_model": v2.engagement_model.value,
                    "eligibility_status": v2.eligibility_status.value,
                },
            )
            await record_audit_event(
                session,
                actor_type="SYSTEM",
                actor_id=actor_id,
                action="HARD_REJECT",
                entity_type="job",
                entity_id=str(job.id),
                before_json={"lifecycle_status": JobLifecycleStatus.DISCOVERED.value},
                after_json={
                    "lifecycle_status": JobLifecycleStatus.REJECTED.value,
                    "rejection_rules": rejection_rules,
                    "evidence_spans": evidence_spans,
                    "engagement_model": v2.engagement_model.value,
                    "eligibility_status": v2.eligibility_status.value,
                },
                reason=reason,
                correlation_id=correlation_id,
            )

            return EligibilityEvaluationResult(
                job_id=job.id,
                passed=False,
                lifecycle_status=job.lifecycle_status,
                country_code=job.country_code,
                remote_status=job.remote_status,
                engagement_type=job.engagement_type,
                budget_status=job.budget_status,
                rejection_rules=rejection_rules,
                evidence_count=evidence_created,
                engagement_model=v2.engagement_model,
                employment_term=v2.employment_term,
                delivery_mode=v2.delivery_mode,
                scope_type=v2.scope_type,
                duration_bucket=v2.duration_bucket,
                eligibility_status=v2.eligibility_status,
                eligibility_reason_codes=v2.eligibility_reason_codes,
            )

        await session.flush()
        await transition_job_lifecycle(
            session,
            job,
            JobLifecycleStatus.PREFILTERED,
            actor_type="SYSTEM",
            actor_id=actor_id,
            reason="Passed deterministic eligibility pre-filter",
            correlation_id=correlation_id,
            extra_after={
                "country_code": job.country_code,
                "remote_status": job.remote_status.value,
                "engagement_type": job.engagement_type.value,
                "budget_status": job.budget_status.value,
                "engagement_model": v2.engagement_model.value,
                "delivery_mode": v2.delivery_mode.value,
                "duration_bucket": v2.duration_bucket.value,
                "eligibility_status": v2.eligibility_status.value,
            },
        )

        return EligibilityEvaluationResult(
            job_id=job.id,
            passed=True,
            lifecycle_status=job.lifecycle_status,
            country_code=job.country_code,
            remote_status=job.remote_status,
            engagement_type=job.engagement_type,
            budget_status=job.budget_status,
            rejection_rules=[],
            evidence_count=evidence_created,
            engagement_model=v2.engagement_model,
            employment_term=v2.employment_term,
            delivery_mode=v2.delivery_mode,
            scope_type=v2.scope_type,
            duration_bucket=v2.duration_bucket,
            eligibility_status=v2.eligibility_status,
            eligibility_reason_codes=v2.eligibility_reason_codes,
        )
