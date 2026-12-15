"""Qualification scoring persistence and audited manual disposition override service."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings, get_settings
from backend.core.errors import ConflictError, NotFoundError, ValidationFailedError
from backend.db.models.capability import Capability
from backend.db.models.enums import (
    DeliveryMode,
    Disposition,
    DurationBucket,
    EligibilityStatus,
    EmploymentTerm,
    EngagementModel,
    HiringStatus,
    JobLifecycleStatus,
    ScopeType,
)
from backend.db.models.job import Job, JobAnalysis, JobEvidence, JobScore
from backend.db.models.outreach import Contact
from backend.modules.audit.service import record_audit_event
from backend.modules.eligibility.lifecycle import (
    ALLOWED_LIFECYCLE_TRANSITIONS,
    transition_job_lifecycle,
)
from backend.modules.eligibility.rules import (
    classify_duration_bucket,
    detect_hard_reject_rules,
)
from backend.modules.qualification.scorer import (
    RULE_VERSION,
    RULE_VERSION_V2,
    SCORE_VERSION,
    SCORE_VERSION_V2,
    compute_job_score,
)
from backend.modules.queueing.priority_queue import PriorityQueueService


_CLOSED_HIRING_STATUSES = frozenset(
    {
        HiringStatus.CLOSED,
        HiringStatus.FILLED,
        HiringStatus.AWARDED,
        HiringStatus.DELISTED,
    }
)


def _parse_enum_val(enum_cls: type[Any], raw: Any) -> Any:
    if raw is None:
        return None
    if isinstance(raw, enum_cls):
        return raw
    cleaned = str(raw).strip().upper()
    if not cleaned:
        return None
    try:
        return enum_cls(cleaned)
    except ValueError:
        return None


def _recompute_v2_eligibility(job: Job, analysis: JobAnalysis | None) -> None:
    """Recompute Job.eligibility_status & reason codes from current v2 fields and analysis."""
    analysis_json: dict[str, Any] = (
        dict(analysis.result_json)
        if analysis is not None and isinstance(analysis.result_json, dict)
        else {}
    )
    ai_eng_model = _parse_enum_val(EngagementModel, analysis_json.get("engagement_model"))
    ai_emp_term = _parse_enum_val(EmploymentTerm, analysis_json.get("employment_term"))
    ai_delivery = _parse_enum_val(DeliveryMode, analysis_json.get("delivery_mode"))
    ai_scope = _parse_enum_val(ScopeType, analysis_json.get("scope_type"))
    ai_dur_bucket = _parse_enum_val(DurationBucket, analysis_json.get("duration_bucket"))

    job_eng_model = _parse_enum_val(EngagementModel, job.engagement_model)
    job_emp_term = _parse_enum_val(EmploymentTerm, job.employment_term)
    job_delivery = _parse_enum_val(DeliveryMode, job.delivery_mode)
    job_scope = _parse_enum_val(ScopeType, job.scope_type)
    job_dur_bucket = _parse_enum_val(DurationBucket, job.duration_bucket)

    eff_eng_model = (
        job_eng_model
        if job_eng_model not in (None, EngagementModel.UNKNOWN)
        else (ai_eng_model or EngagementModel.UNKNOWN)
    )
    eff_emp_term = (
        job_emp_term
        if job_emp_term not in (None, EmploymentTerm.UNKNOWN)
        else (ai_emp_term or EmploymentTerm.UNKNOWN)
    )
    eff_delivery = (
        job_delivery
        if job_delivery not in (None, DeliveryMode.UNKNOWN)
        else (ai_delivery or DeliveryMode.UNKNOWN)
    )
    eff_scope = (
        job_scope
        if job_scope not in (None, ScopeType.UNKNOWN)
        else (ai_scope or ScopeType.UNKNOWN)
    )
    eff_dur_bucket = (
        job_dur_bucket
        if job_dur_bucket not in (None, DurationBucket.UNKNOWN)
        else (ai_dur_bucket or DurationBucket.UNKNOWN)
    )

    duration_obj = (
        analysis_json.get("duration")
        if isinstance(analysis_json.get("duration"), dict)
        else {}
    )
    min_days = (
        job.duration_min_days
        if job.duration_min_days is not None
        else duration_obj.get("min_days")
    )
    max_days = (
        job.duration_max_days
        if job.duration_max_days is not None
        else duration_obj.get("max_days")
    )
    if eff_dur_bucket == DurationBucket.UNKNOWN and (
        min_days is not None or max_days is not None
    ):
        eff_dur_bucket, _, _, _ = classify_duration_bucket(
            title=job.title,
            description=job.description,
            duration_min_days=int(min_days) if min_days is not None else None,
            duration_max_days=int(max_days) if max_days is not None else None,
        )

    hard_findings = detect_hard_reject_rules(
        title=job.title,
        description=job.description,
        country_code=job.country_code,
        location_text=job.location_text,
        remote_status=job.remote_status,
        engagement_type=job.engagement_type,
        duration_min_days=int(min_days) if min_days is not None else None,
        duration_max_days=int(max_days) if max_days is not None else None,
        duration_bucket=eff_dur_bucket,
        engagement_model=eff_eng_model,
        delivery_mode=eff_delivery,
    )
    hard_codes = list(dict.fromkeys(f.rule_code for f in hard_findings))

    if job.hiring_status in _CLOSED_HIRING_STATUSES:
        code = f"HIRING_{job.hiring_status.value}"
        if code not in hard_codes:
            hard_codes.append(code)
    if (
        (eff_eng_model == EngagementModel.EMPLOYEE or ai_eng_model == EngagementModel.EMPLOYEE)
        and "FULL_TIME_ROLE" not in hard_codes
        and "AI_ENGAGEMENT_EMPLOYEE" not in hard_codes
    ):
        hard_codes.append("AI_ENGAGEMENT_EMPLOYEE")
    for term_val in (eff_emp_term, ai_emp_term):
        if term_val in {EmploymentTerm.ONGOING, EmploymentTerm.PERMANENT}:
            code = f"AI_TERM_{term_val.value}"
            if code not in hard_codes:
                hard_codes.append(code)
    if (
        eff_scope == ScopeType.ONGOING_RESPONSIBILITIES
        or ai_scope == ScopeType.ONGOING_RESPONSIBILITIES
    ) and "AI_ONGOING_RESPONSIBILITIES" not in hard_codes:
        hard_codes.append("AI_ONGOING_RESPONSIBILITIES")
    if (
        eff_dur_bucket == DurationBucket.OVER_8_WEEKS
        or ai_dur_bucket == DurationBucket.OVER_8_WEEKS
    ) and "DURATION_OVER_8_WEEKS" not in hard_codes:
        hard_codes.append("DURATION_OVER_8_WEEKS")
    for deliv_val in (eff_delivery, ai_delivery):
        if deliv_val in {DeliveryMode.ONSITE, DeliveryMode.HYBRID}:
            code = (
                "ONSITE_REQUIRED"
                if deliv_val == DeliveryMode.ONSITE
                else "HYBRID_REQUIRED"
            )
            if code not in hard_codes:
                hard_codes.append(code)

    if hard_codes:
        job.eligibility_status = EligibilityStatus.REJECT
        job.eligibility_reason_codes_json = hard_codes
        return

    confirmed_eligible = (
        eff_eng_model
        in {EngagementModel.FREELANCE_PROJECT, EngagementModel.FREELANCE_CONTRACT}
        and eff_delivery == DeliveryMode.REMOTE
        and eff_scope == ScopeType.DEFINED_DELIVERABLES
        and eff_dur_bucket
        in {DurationBucket.MICRO_1_5_DAYS, DurationBucket.SHORT_1_8_WEEKS}
    )
    if confirmed_eligible:
        job.eligibility_status = EligibilityStatus.ELIGIBLE
        job.eligibility_reason_codes_json = []
        return

    review_codes: list[str] = []
    if eff_eng_model not in {
        EngagementModel.FREELANCE_PROJECT,
        EngagementModel.FREELANCE_CONTRACT,
    }:
        review_codes.append("UNKNOWN_ENGAGEMENT_MODEL")
    if eff_dur_bucket not in {
        DurationBucket.MICRO_1_5_DAYS,
        DurationBucket.SHORT_1_8_WEEKS,
    }:
        review_codes.append("UNKNOWN_DURATION")
    if eff_scope != ScopeType.DEFINED_DELIVERABLES:
        review_codes.append("UNCLEAR_SCOPE_TYPE")
    if eff_delivery != DeliveryMode.REMOTE:
        review_codes.append("UNKNOWN_DELIVERY_MODE")

    job.eligibility_status = EligibilityStatus.REVIEW
    job.eligibility_reason_codes_json = review_codes


class QualificationService:
    """Persists deterministic JobScore records and audited manual disposition overrides."""

    @staticmethod
    async def get_latest_score(
        session: AsyncSession,
        job_id: uuid.UUID,
    ) -> JobScore | None:
        stmt = (
            select(JobScore)
            .where(JobScore.job_id == job_id)
            .order_by(JobScore.created_at.desc(), JobScore.id.desc())
            .limit(1)
        )
        return (await session.execute(stmt)).scalar_one_or_none()

    @staticmethod
    async def score_job(
        session: AsyncSession,
        job_or_id: Job | uuid.UUID,
        *,
        analysis: JobAnalysis | None = None,
        score_version: str | None = None,
        rule_version: str | None = None,
        settings: Settings | None = None,
        actor_id: str = "qualification_scorer",
        correlation_id: str | None = None,
        commit: bool = False,
    ) -> JobScore:
        """Compute and persist a deterministic JobScore record for a Job."""
        cfg = settings or get_settings()
        if score_version is None:
            if cfg.classifier_v2_mode == "active":
                resolved_score_version = SCORE_VERSION_V2
                resolved_rule_version = rule_version or RULE_VERSION_V2
            else:
                resolved_score_version = SCORE_VERSION
                resolved_rule_version = rule_version or RULE_VERSION
        else:
            resolved_score_version = score_version
            resolved_rule_version = rule_version or (
                RULE_VERSION_V2
                if resolved_score_version == SCORE_VERSION_V2
                else RULE_VERSION
            )

        if isinstance(job_or_id, uuid.UUID):
            job = await session.get(Job, job_or_id)
            if job is None:
                raise NotFoundError(f"Job {job_or_id} not found.")
        else:
            job = job_or_id

        if analysis is None:
            analysis = (
                await session.execute(
                    select(JobAnalysis)
                    .where(JobAnalysis.job_id == job.id)
                    .order_by(JobAnalysis.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

        evidences = list(
            (
                await session.execute(
                    select(JobEvidence).where(JobEvidence.job_id == job.id)
                )
            )
            .scalars()
            .all()
        )
        capabilities = list(
            (
                await session.execute(
                    select(Capability).where(Capability.active.is_(True))
                )
            )
            .scalars()
            .all()
        )
        contacts = list(
            (
                await session.execute(
                    select(Contact).where(Contact.job_id == job.id)
                )
            )
            .scalars()
            .all()
        )

        if resolved_score_version == SCORE_VERSION_V2:
            _recompute_v2_eligibility(job, analysis)

        breakdown = compute_job_score(
            job,
            analysis=analysis,
            evidences=evidences,
            capabilities=capabilities,
            contacts=contacts,
            score_version=resolved_score_version,
            rule_version=resolved_rule_version,
        )

        if cfg.classifier_v2_mode == "shadow" and resolved_score_version != SCORE_VERSION_V2:
            shadow_v2 = compute_job_score(
                job,
                analysis=analysis,
                evidences=evidences,
                capabilities=capabilities,
                contacts=contacts,
                score_version=SCORE_VERSION_V2,
                rule_version=RULE_VERSION_V2,
            )
            breakdown.reason_json["v2_shadow"] = {
                "shadow": True,
                "score_version": shadow_v2.score_version,
                "rule_version": shadow_v2.rule_version,
                "total_score": float(shadow_v2.total_score),
                "delivery_fit_score": float(shadow_v2.delivery_fit_score),
                "disposition": shadow_v2.disposition.value,
                "hard_rejection_rules": shadow_v2.hard_rejection_rules,
                "review_cap_reasons": shadow_v2.reason_json.get("review_cap_reasons", []),
            }

        if breakdown.disposition == Disposition.REJECT and breakdown.hard_rejection_rules:
            job.eligibility_status = EligibilityStatus.REJECT
            job.eligibility_reason_codes_json = list(breakdown.hard_rejection_rules)
        elif resolved_score_version == SCORE_VERSION_V2:
            if breakdown.reason_json.get("review_cap_reasons"):
                job.eligibility_status = EligibilityStatus.REVIEW
                job.eligibility_reason_codes_json = list(
                    breakdown.reason_json["review_cap_reasons"]
                )
            elif (
                breakdown.disposition == Disposition.PRIORITY
                or job.eligibility_status == EligibilityStatus.ELIGIBLE
            ):
                job.eligibility_status = EligibilityStatus.ELIGIBLE
                job.eligibility_reason_codes_json = []
        elif breakdown.disposition == Disposition.REVIEW or breakdown.reason_json.get(
            "review_cap_reasons"
        ):
            job.eligibility_status = EligibilityStatus.REVIEW
            cap_reasons = list(breakdown.reason_json.get("review_cap_reasons") or [])
            if cap_reasons:
                job.eligibility_reason_codes_json = cap_reasons
            elif job.eligibility_reason_codes_json is None:
                job.eligibility_reason_codes_json = []
        elif breakdown.disposition == Disposition.PRIORITY:
            job.eligibility_status = EligibilityStatus.ELIGIBLE
            job.eligibility_reason_codes_json = []

        score_row = JobScore(
            job_id=job.id,
            score_version=breakdown.score_version,
            total_score=breakdown.total_score,
            skill_fit_score=breakdown.skill_fit_score,
            scope_score=breakdown.scope_score,
            demand_score=breakdown.demand_score,
            budget_score=breakdown.budget_score,
            contact_score=breakdown.contact_score,
            delivery_fit_score=breakdown.delivery_fit_score,
            disposition=breakdown.disposition,
            is_manual_override=False,
            reason_json=breakdown.reason_json,
        )
        session.add(score_row)
        await session.flush()

        # Align lifecycle status deterministically without violating allowed transitions.
        target_lifecycle: JobLifecycleStatus | None = None
        if breakdown.disposition in {Disposition.PRIORITY, Disposition.REVIEW}:
            if job.lifecycle_status == JobLifecycleStatus.ANALYZED:
                target_lifecycle = JobLifecycleStatus.QUALIFIED
        elif breakdown.disposition == Disposition.REJECT:
            if JobLifecycleStatus.REJECTED in ALLOWED_LIFECYCLE_TRANSITIONS.get(
                job.lifecycle_status, frozenset()
            ):
                target_lifecycle = JobLifecycleStatus.REJECTED

        if target_lifecycle is not None:
            await transition_job_lifecycle(
                session,
                job,
                target_lifecycle,
                actor_type="SYSTEM",
                actor_id=actor_id,
                reason=(
                    f"Scored {float(breakdown.total_score):.2f} -> {breakdown.disposition.value}"
                ),
                correlation_id=correlation_id,
                extra_after={
                    "score_id": str(score_row.id),
                    "total_score": float(breakdown.total_score),
                    "disposition": breakdown.disposition.value,
                },
            )

        await record_audit_event(
            session,
            actor_type="SYSTEM",
            actor_id=actor_id,
            action="SCORE_JOB",
            entity_type="job",
            entity_id=str(job.id),
            after_json={
                "score_id": str(score_row.id),
                "score_version": breakdown.score_version,
                "rule_version": breakdown.rule_version,
                "total_score": float(breakdown.total_score),
                "disposition": breakdown.disposition.value,
                "hard_rejection_rules": breakdown.hard_rejection_rules,
            },
            reason=f"Deterministic scoring completed ({breakdown.disposition.value}).",
            correlation_id=correlation_id,
        )

        if target_lifecycle == JobLifecycleStatus.QUALIFIED or (
            job.lifecycle_status == JobLifecycleStatus.QUALIFIED
            and breakdown.disposition in {Disposition.PRIORITY, Disposition.REVIEW}
        ):
            await PriorityQueueService.enqueue_job(
                session, job, score_snapshot=score_row.total_score
            )

        if commit:
            await session.commit()
            await session.refresh(score_row)

        return score_row

    @staticmethod
    async def override_disposition(
        session: AsyncSession,
        job_id: uuid.UUID,
        *,
        disposition: Disposition,
        reason: str,
        actor_id: str,
        correlation_id: str | None = None,
        commit: bool = False,
    ) -> JobScore:
        """Manually override a job disposition while preserving original JobScore untouched."""
        cleaned_reason = (reason or "").strip()
        if len(cleaned_reason) < 3:
            raise ValidationFailedError(
                "A non-empty override reason (min 3 characters) is required.",
                details={"field": "reason"},
            )
        cleaned_actor = (actor_id or "").strip()
        if not cleaned_actor:
            raise ValidationFailedError("Operator identity is required for disposition override.")

        job = await session.get(Job, job_id)
        if job is None:
            raise NotFoundError(f"Job {job_id} not found.")
        if job.lifecycle_status == JobLifecycleStatus.ARCHIVED:
            raise ConflictError("Cannot override disposition on an archived job.")

        latest_score = await QualificationService.get_latest_score(session, job.id)
        previous_disposition = (
            latest_score.disposition.value if latest_score is not None else None
        )
        previous_lifecycle = job.lifecycle_status.value

        zero = Decimal("0.00")
        override_reason_json: dict[str, Any] = {
            "manual_override": True,
            "score_version": latest_score.score_version if latest_score else SCORE_VERSION,
            "rule_version": RULE_VERSION,
            "original_score_id": str(latest_score.id) if latest_score else None,
            "previous_disposition": previous_disposition,
            "override_reason": cleaned_reason,
        }

        override_row = JobScore(
            job_id=job.id,
            score_version=latest_score.score_version if latest_score else SCORE_VERSION,
            total_score=latest_score.total_score if latest_score else zero,
            skill_fit_score=latest_score.skill_fit_score if latest_score else zero,
            scope_score=latest_score.scope_score if latest_score else zero,
            demand_score=latest_score.demand_score if latest_score else zero,
            budget_score=latest_score.budget_score if latest_score else zero,
            contact_score=latest_score.contact_score if latest_score else zero,
            delivery_fit_score=latest_score.delivery_fit_score if latest_score else zero,
            disposition=disposition,
            is_manual_override=True,
            override_reason=cleaned_reason,
            overridden_by=cleaned_actor,
            reason_json=override_reason_json,
        )
        session.add(override_row)
        await session.flush()

        if disposition == Disposition.REJECT:
            if job.lifecycle_status != JobLifecycleStatus.REJECTED:
                if JobLifecycleStatus.REJECTED in ALLOWED_LIFECYCLE_TRANSITIONS.get(
                    job.lifecycle_status, frozenset()
                ):
                    await transition_job_lifecycle(
                        session,
                        job,
                        JobLifecycleStatus.REJECTED,
                        actor_type="OPERATOR",
                        actor_id=cleaned_actor,
                        reason=cleaned_reason,
                        correlation_id=correlation_id,
                    )
                else:
                    job.lifecycle_status = JobLifecycleStatus.REJECTED
        else:
            if job.lifecycle_status in {
                JobLifecycleStatus.ANALYZED,
                JobLifecycleStatus.REJECTED,
            }:
                if job.lifecycle_status == JobLifecycleStatus.ANALYZED:
                    await transition_job_lifecycle(
                        session,
                        job,
                        JobLifecycleStatus.QUALIFIED,
                        actor_type="OPERATOR",
                        actor_id=cleaned_actor,
                        reason=cleaned_reason,
                        correlation_id=correlation_id,
                    )
                else:
                    # Operator rescuing a previously rejected job back into QUALIFIED.
                    job.lifecycle_status = JobLifecycleStatus.QUALIFIED

        await session.flush()

        await record_audit_event(
            session,
            actor_type="OPERATOR",
            actor_id=cleaned_actor,
            action="MANUAL_DISPOSITION_OVERRIDE",
            entity_type="job",
            entity_id=str(job.id),
            before_json={
                "disposition": previous_disposition,
                "lifecycle_status": previous_lifecycle,
                "score_id": str(latest_score.id) if latest_score else None,
            },
            after_json={
                "disposition": disposition.value,
                "lifecycle_status": job.lifecycle_status.value,
                "score_id": str(override_row.id),
                "is_manual_override": True,
            },
            reason=cleaned_reason,
            correlation_id=correlation_id,
        )

        if (
            disposition != Disposition.REJECT
            and job.lifecycle_status == JobLifecycleStatus.QUALIFIED
        ):
            await PriorityQueueService.enqueue_job(
                session, job, score_snapshot=override_row.total_score
            )

        if commit:
            await session.commit()
            await session.refresh(override_row)

        return override_row
