"""Qualification scoring persistence and audited manual disposition override service."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import ConflictError, NotFoundError, ValidationFailedError
from backend.db.models.capability import Capability
from backend.db.models.enums import Disposition, JobLifecycleStatus
from backend.db.models.job import Job, JobAnalysis, JobEvidence, JobScore
from backend.db.models.outreach import Contact
from backend.modules.audit.service import record_audit_event
from backend.modules.eligibility.lifecycle import (
    ALLOWED_LIFECYCLE_TRANSITIONS,
    transition_job_lifecycle,
)
from backend.modules.qualification.scorer import (
    RULE_VERSION,
    SCORE_VERSION,
    compute_job_score,
)
from backend.modules.queueing.priority_queue import PriorityQueueService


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
        score_version: str = SCORE_VERSION,
        rule_version: str = RULE_VERSION,
        actor_id: str = "qualification_scorer",
        correlation_id: str | None = None,
        commit: bool = False,
    ) -> JobScore:
        """Compute and persist a deterministic JobScore record for a Job."""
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

        breakdown = compute_job_score(
            job,
            analysis=analysis,
            evidences=evidences,
            capabilities=capabilities,
            contacts=contacts,
            score_version=score_version,
            rule_version=rule_version,
        )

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
