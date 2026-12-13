"""Explicit 12-state job lifecycle transition helper with audit trail and retry protection."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import ConflictError
from backend.db.models import AuditEvent, Job
from backend.db.models.enums import JobLifecycleStatus
from backend.modules.audit.service import record_audit_event

ALLOWED_LIFECYCLE_TRANSITIONS: dict[JobLifecycleStatus, frozenset[JobLifecycleStatus]] = {
    JobLifecycleStatus.DISCOVERED: frozenset(
        {
            JobLifecycleStatus.PREFILTERED,
            JobLifecycleStatus.REJECTED,
            JobLifecycleStatus.ARCHIVED,
        }
    ),
    JobLifecycleStatus.PREFILTERED: frozenset(
        {
            JobLifecycleStatus.ANALYSIS_PENDING,
            JobLifecycleStatus.REJECTED,
            JobLifecycleStatus.ARCHIVED,
        }
    ),
    JobLifecycleStatus.ANALYSIS_PENDING: frozenset(
        {
            JobLifecycleStatus.ANALYZED,
            JobLifecycleStatus.AI_FAILED,
            JobLifecycleStatus.REJECTED,
            JobLifecycleStatus.ARCHIVED,
        }
    ),
    JobLifecycleStatus.ANALYZED: frozenset(
        {
            JobLifecycleStatus.QUALIFIED,
            JobLifecycleStatus.REJECTED,
            JobLifecycleStatus.ARCHIVED,
        }
    ),
    JobLifecycleStatus.AI_FAILED: frozenset(
        {
            JobLifecycleStatus.ANALYSIS_PENDING,
            JobLifecycleStatus.REJECTED,
            JobLifecycleStatus.ARCHIVED,
        }
    ),
    JobLifecycleStatus.QUALIFIED: frozenset(
        {
            JobLifecycleStatus.DEEP_ANALYSIS_PENDING,
            JobLifecycleStatus.CONTACT_PENDING,
            JobLifecycleStatus.REJECTED,
            JobLifecycleStatus.ARCHIVED,
        }
    ),
    JobLifecycleStatus.DEEP_ANALYSIS_PENDING: frozenset(
        {
            JobLifecycleStatus.DEEP_ANALYZED,
            JobLifecycleStatus.AI_FAILED,
            JobLifecycleStatus.REJECTED,
            JobLifecycleStatus.ARCHIVED,
        }
    ),
    JobLifecycleStatus.DEEP_ANALYZED: frozenset(
        {
            JobLifecycleStatus.CONTACT_PENDING,
            JobLifecycleStatus.REJECTED,
            JobLifecycleStatus.ARCHIVED,
        }
    ),
    JobLifecycleStatus.CONTACT_PENDING: frozenset(
        {
            JobLifecycleStatus.CONTACT_READY,
            JobLifecycleStatus.REJECTED,
            JobLifecycleStatus.ARCHIVED,
        }
    ),
    JobLifecycleStatus.CONTACT_READY: frozenset(
        {
            JobLifecycleStatus.REJECTED,
            JobLifecycleStatus.ARCHIVED,
        }
    ),
    JobLifecycleStatus.REJECTED: frozenset(
        {
            JobLifecycleStatus.ARCHIVED,
        }
    ),
    JobLifecycleStatus.ARCHIVED: frozenset(),
}

REANALYZABLE_SOURCE_STATES: frozenset[JobLifecycleStatus] = frozenset(
    {
        JobLifecycleStatus.PREFILTERED,
        JobLifecycleStatus.ANALYSIS_PENDING,
        JobLifecycleStatus.ANALYZED,
        JobLifecycleStatus.AI_FAILED,
        JobLifecycleStatus.QUALIFIED,
        JobLifecycleStatus.DEEP_ANALYSIS_PENDING,
        JobLifecycleStatus.DEEP_ANALYZED,
        JobLifecycleStatus.CONTACT_PENDING,
        JobLifecycleStatus.CONTACT_READY,
        JobLifecycleStatus.REJECTED,
    }
)


async def transition_job_lifecycle(
    session: AsyncSession,
    job: Job,
    target_status: JobLifecycleStatus,
    *,
    actor_type: str = "SYSTEM",
    actor_id: str = "pipeline",
    reason: str | None = None,
    reanalysis_version: str | None = None,
    correlation_id: str | None = None,
    extra_after: dict[str, Any] | None = None,
) -> AuditEvent:
    """Explicitly transition a Job across the 12-state lifecycle and persist an AuditEvent.

    Prevents backward/duplicate retries unless an intentional ``reanalysis_version`` is provided
    for transitioning a non-archived job to ``ANALYSIS_PENDING`` or ``DEEP_ANALYSIS_PENDING``.
    """
    current_status = job.lifecycle_status
    cleaned_reanalysis = reanalysis_version.strip() if reanalysis_version and reanalysis_version.strip() else None

    if cleaned_reanalysis is not None:
        if current_status == JobLifecycleStatus.ARCHIVED:
            raise ConflictError(
                "Archived jobs cannot be reanalyzed directly.",
                details={"from": current_status.value, "to": target_status.value},
            )
        if target_status not in {
            JobLifecycleStatus.ANALYSIS_PENDING,
            JobLifecycleStatus.DEEP_ANALYSIS_PENDING,
        } or current_status not in REANALYZABLE_SOURCE_STATES:
            raise ConflictError(
                f"Reanalysis version '{cleaned_reanalysis}' cannot transition {current_status.value} -> {target_status.value}.",
                details={
                    "from": current_status.value,
                    "to": target_status.value,
                    "reanalysis_version": cleaned_reanalysis,
                },
            )
    else:
        allowed_targets = ALLOWED_LIFECYCLE_TRANSITIONS.get(current_status, frozenset())
        if target_status not in allowed_targets:
            raise ConflictError(
                f"Invalid job lifecycle transition: {current_status.value} -> {target_status.value}.",
                details={"from": current_status.value, "to": target_status.value},
            )

    before_json: dict[str, Any] = {"lifecycle_status": current_status.value}
    after_json: dict[str, Any] = {"lifecycle_status": target_status.value}
    if cleaned_reanalysis is not None:
        after_json["reanalysis_version"] = cleaned_reanalysis
    if extra_after:
        after_json.update(extra_after)

    job.lifecycle_status = target_status
    await session.flush()

    resolved_reason = reason or (
        f"Intentional reanalysis version {cleaned_reanalysis}"
        if cleaned_reanalysis
        else f"Transitioned {current_status.value} -> {target_status.value}"
    )

    return await record_audit_event(
        session,
        actor_type=actor_type,
        actor_id=actor_id,
        action="JOB_LIFECYCLE_TRANSITION",
        entity_type="job",
        entity_id=str(job.id),
        before_json=before_json,
        after_json=after_json,
        reason=resolved_reason,
        correlation_id=correlation_id,
    )
