"""Server-filtered Jobs explorer, detail, disposition override, reanalyze, archive, notes, and contacts routes."""

from __future__ import annotations

import contextlib
import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.apps.api.deps import get_current_operator, get_db, get_request_id
from backend.apps.api.schemas import (
    ApiResponse,
    AuditEventData,
    JobAnalysisData,
    JobArchiveRequest,
    JobContactData,
    JobDetailData,
    JobDispositionPatchRequest,
    JobDraftRequest,
    JobEvidenceData,
    JobNoteCreateRequest,
    JobNoteData,
    JobReanalyzeRequest,
    JobReanalyzeResponseData,
    JobScoreBreakdownData,
    JobSummaryData,
    OperatorProfile,
    OutreachDraftData,
    envelope,
)
from backend.core.config import Settings, get_settings
from backend.core.errors import (
    ConflictError,
    NotFoundError,
    PolicyViolationError,
    ValidationFailedError,
)
from backend.core.logging import redact_secrets
from backend.db.models.enums import (
    AnalysisKind,
    ContactStatus,
    DemandType,
    Disposition,
    DurationBucket,
    EligibilityStatus,
    EngagementModel,
    EngagementType,
    JobLifecycleStatus,
    RemoteStatus,
)
from backend.db.models.job import (
    Job,
    JobAnalysis,
    JobEvidence,
    JobNote,
    JobScore,
)
from backend.db.models.operations import AuditEvent
from backend.db.models.outreach import Contact
from backend.db.models.source import Source
from backend.integrations.gemini.client import GeminiClient, GoogleGenAIClient
from backend.integrations.gemini.pool import build_gemini_client
from backend.modules.audit.service import record_audit_event
from backend.modules.contacts.service import ContactService
from backend.modules.eligibility.lifecycle import transition_job_lifecycle
from backend.modules.outreach.drafter import OutreachDrafter
from backend.modules.outreach.service import OutreachService
from backend.modules.qualification.service import QualificationService
from backend.modules.queueing.idempotency import IdempotencyHelper, build_idempotency_key
from backend.modules.queueing.priority_queue import PriorityQueueService
from backend.modules.queueing.redis_client import RedisClientWrapper
from backend.modules.sources.policy import is_platform_messaging_only_source

router = APIRouter(prefix="/jobs", tags=["Jobs"])
_idempotency = IdempotencyHelper()
_DEFAULT_GOOGLE_GENAI_CLIENT = GoogleGenAIClient


def _build_route_gemini_client(
    settings: Settings,
) -> tuple[GeminiClient, RedisClientWrapper | None]:
    """Return rotating pool client while preserving test monkeypatches on GoogleGenAIClient."""
    if GoogleGenAIClient is not _DEFAULT_GOOGLE_GENAI_CLIENT:
        return GoogleGenAIClient(settings=settings), None
    redis_wrapper: RedisClientWrapper | None = None
    if (settings.redis_url or "").strip():
        redis_wrapper = RedisClientWrapper(
            settings.redis_url,
            connect_timeout=1.0,
            socket_timeout=1.0,
        )
    return build_gemini_client(settings, redis_client=redis_wrapper), redis_wrapper


def _format_duration_label(min_days: int | None, max_days: int | None) -> str | None:
    if min_days is not None and max_days is not None:
        return f"{min_days}d" if min_days == max_days else f"{min_days}-{max_days}d"
    if min_days is not None:
        return f"{min_days}+d"
    if max_days is not None:
        return f"<={max_days}d"
    return None


def _format_budget_label(
    budget_min: Any,
    budget_max: Any,
    currency: str | None,
) -> str | None:
    cur = (currency or "USD").strip().upper()
    if budget_min is not None and budget_max is not None:
        lo = float(budget_min)
        hi = float(budget_max)
        if lo == hi:
            return f"{cur} {lo:,.0f}"
        return f"{cur} {lo:,.0f}-{hi:,.0f}"
    if budget_min is not None:
        return f"{cur} {float(budget_min):,.0f}+"
    if budget_max is not None:
        return f"{cur} <={float(budget_max):,.0f}"
    return None


def _serialize_score(score: JobScore) -> dict[str, Any]:
    return JobScoreBreakdownData(
        id=score.id,
        score_version=score.score_version,
        total_score=float(score.total_score),
        skill_fit_score=float(score.skill_fit_score),
        scope_score=float(score.scope_score),
        demand_score=float(score.demand_score),
        budget_score=float(score.budget_score),
        contact_score=float(score.contact_score),
        delivery_fit_score=float(score.delivery_fit_score),
        disposition=score.disposition.value,  # type: ignore[arg-type]
        is_manual_override=bool(score.is_manual_override),
        override_reason=score.override_reason,
        overridden_by=score.overridden_by,
        reason_json=dict(score.reason_json or {}),
        created_at=score.created_at,
    ).model_dump(mode="json")


def _serialize_contact(contact: Contact) -> dict[str, Any]:
    return JobContactData(
        id=contact.id,
        job_id=contact.job_id,
        email_address=contact.email_address,
        email_normalized=contact.email_normalized,
        contact_name=contact.contact_name,
        contact_role=contact.contact_role,
        contact_type=contact.contact_type,
        contact_status=contact.contact_status.value,
        evidence_url=contact.evidence_url,
        evidence_text=contact.evidence_text,
        verified_at=contact.verified_at,
        verification_method=contact.verification_method,
    ).model_dump(mode="json")


def _serialize_note(note: JobNote) -> dict[str, Any]:
    return JobNoteData(
        id=note.id,
        job_id=note.job_id,
        author=note.author,
        note_text=note.note_text,
        created_at=note.created_at,
        updated_at=note.updated_at,
    ).model_dump(mode="json")


def _enum_value(value: Any) -> str | None:
    if value is None:
        return None
    return value.value if hasattr(value, "value") else str(value)


def _serialize_job_summary(
    job: Job,
    *,
    source_name: str,
    latest_score: JobScore | None,
) -> dict[str, Any]:
    return JobSummaryData(
        id=job.id,
        title=job.title,
        source_id=job.primary_source_id,
        source_name=source_name,
        canonical_url=job.canonical_url,
        country_code=job.country_code,
        demand_type=job.demand_type.value,
        remote_status=job.remote_status.value,
        engagement_type=job.engagement_type.value,
        engagement_model=_enum_value(getattr(job, "engagement_model", None)),
        employment_term=_enum_value(getattr(job, "employment_term", None)),
        delivery_mode=_enum_value(getattr(job, "delivery_mode", None)),
        scope_type=_enum_value(getattr(job, "scope_type", None)),
        duration_bucket=_enum_value(getattr(job, "duration_bucket", None)),
        eligibility_status=_enum_value(getattr(job, "eligibility_status", None)),
        eligibility_reason_codes=[
            str(code)
            for code in (getattr(job, "eligibility_reason_codes_json", None) or [])
        ],
        classification_confidence=(
            float(job.classification_confidence)
            if getattr(job, "classification_confidence", None) is not None
            else None
        ),
        classification_reason=getattr(job, "classification_reason", None),
        duration_label=_format_duration_label(job.duration_min_days, job.duration_max_days),
        budget_status=job.budget_status.value,
        budget_label=_format_budget_label(job.budget_min, job.budget_max, job.budget_currency),
        total_score=float(latest_score.total_score) if latest_score is not None else None,
        disposition=latest_score.disposition.value if latest_score is not None else None,  # type: ignore[arg-type]
        hiring_status=job.hiring_status.value,
        last_verified_at=job.last_verified_at,
        contact_status=job.contact_status.value if job.contact_status is not None else "UNKNOWN",
        lifecycle_status=job.lifecycle_status.value,
        discovered_at=job.created_at,
    ).model_dump(mode="json")


async def _build_job_detail(session: AsyncSession, job: Job) -> dict[str, Any]:
    source = await session.get(Source, job.primary_source_id)
    source_name = source.name if source is not None else "Unknown Source"

    evidences = list(
        (
            await session.execute(
                select(JobEvidence)
                .where(JobEvidence.job_id == job.id)
                .order_by(JobEvidence.observed_at.desc())
            )
        )
        .scalars()
        .all()
    )
    analyses = list(
        (
            await session.execute(
                select(JobAnalysis)
                .where(JobAnalysis.job_id == job.id)
                .order_by(JobAnalysis.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    scores = list(
        (
            await session.execute(
                select(JobScore)
                .where(JobScore.job_id == job.id)
                .order_by(JobScore.created_at.desc(), JobScore.id.desc())
            )
        )
        .scalars()
        .all()
    )
    contacts = list(
        (
            await session.execute(
                select(Contact)
                .where(Contact.job_id == job.id)
                .order_by(Contact.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    notes = list(
        (
            await session.execute(
                select(JobNote)
                .where(JobNote.job_id == job.id)
                .order_by(JobNote.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    audit_rows = list(
        (
            await session.execute(
                select(AuditEvent)
                .where(
                    AuditEvent.entity_type == "job",
                    AuditEvent.entity_id == str(job.id),
                )
                .order_by(AuditEvent.created_at.desc())
                .limit(50)
            )
        )
        .scalars()
        .all()
    )

    latest_score = scores[0] if scores else None
    summary = _serialize_job_summary(
        job, source_name=source_name, latest_score=latest_score
    )

    detail = JobDetailData(
        **summary,
        external_id=job.external_id,
        description=job.description,
        location_text=job.location_text,
        duration_min_days=job.duration_min_days,
        duration_max_days=job.duration_max_days,
        budget_min=float(job.budget_min) if job.budget_min is not None else None,
        budget_max=float(job.budget_max) if job.budget_max is not None else None,
        budget_currency=job.budget_currency,
        posted_at=job.posted_at,
        last_activity_at=job.last_activity_at,
        next_check_at=job.next_check_at,
        availability_confidence=float(job.availability_confidence or 0.0),
        application_count=job.application_count,
        evidences=[
            JobEvidenceData(
                id=ev.id,
                evidence_type=ev.evidence_type,
                field_name=ev.field_name,
                quoted_text=ev.quoted_text,
                source_url=ev.source_url,
                observed_at=ev.observed_at,
                confidence=float(ev.confidence),
            )
            for ev in evidences
        ],
        analyses=[
            JobAnalysisData(
                id=an.id,
                analysis_kind=an.analysis_kind.value,
                analysis_version=an.analysis_version,
                provider=an.provider,
                model=an.model,
                prompt_version=an.prompt_version,
                schema_version=an.schema_version,
                confidence=float(an.confidence),
                status=an.status,
                result_json=dict(an.result_json or {}),
                created_at=an.created_at,
            )
            for an in analyses
        ],
        latest_score=(
            JobScoreBreakdownData(**_serialize_score(latest_score))
            if latest_score is not None
            else None
        ),
        scores=[JobScoreBreakdownData(**_serialize_score(sc)) for sc in scores],
        contacts=[JobContactData(**_serialize_contact(c)) for c in contacts],
        notes=[JobNoteData(**_serialize_note(n)) for n in notes],
        audit_events=[
            AuditEventData(
                id=ev.id,
                actor_type=str(ev.actor_type),
                actor_id=ev.actor_id,
                action=ev.action,
                entity_type=ev.entity_type,
                entity_id=ev.entity_id,
                before_json=(
                    redact_secrets(ev.before_json)
                    if ev.before_json is not None
                    else None
                ),
                after_json=(
                    redact_secrets(ev.after_json)
                    if ev.after_json is not None
                    else None
                ),
                reason=ev.reason,
                correlation_id=ev.correlation_id,
                created_at=ev.created_at,
            )
            for ev in audit_rows
        ],
    )
    return detail.model_dump(mode="json")


@router.get("", response_model=ApiResponse[list[JobSummaryData]])
async def list_jobs(
    request: Request,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    q: str | None = Query(default=None, max_length=200),
    status_filter: str | None = Query(default=None, alias="status", max_length=32),
    disposition: str | None = Query(default=None, max_length=16),
    demand_type: str | None = Query(default=None, max_length=16),
    country: str | None = Query(default=None, max_length=4),
    remote_status: str | None = Query(default=None, max_length=16),
    engagement_type: str | None = Query(default=None, max_length=32),
    engagement_model: str | None = Query(default=None, max_length=32),
    eligibility_status: str | None = Query(default=None, max_length=32),
    duration_bucket: str | None = Query(default=None, max_length=32),
    contact_status: str | None = Query(default=None, max_length=32),
    source_id: uuid.UUID | None = Query(default=None),
    min_score: float | None = Query(default=None, ge=0.0, le=100.0),
    max_score: float | None = Query(default=None, ge=0.0, le=100.0),
    created_after: datetime | None = Query(default=None),
    created_before: datetime | None = Query(default=None),
    sort_by: str = Query(default="discovered_at", max_length=32),
    sort_dir: str = Query(default="desc", max_length=4),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> dict[str, Any]:
    """Server-side filtered, sorted, and paginated job listings."""
    score_sq = aliased(JobScore)
    latest_score_id_sq = (
        select(score_sq.id)
        .where(score_sq.job_id == Job.id)
        .order_by(score_sq.created_at.desc(), score_sq.id.desc())
        .limit(1)
        .correlate(Job)
        .scalar_subquery()
    )

    stmt = (
        select(Job, Source.name, JobScore)
        .outerjoin(Source, Job.primary_source_id == Source.id)
        .outerjoin(JobScore, JobScore.id == latest_score_id_sq)
        .where(Job.merged_into_job_id.is_(None))
    )
    count_stmt = (
        select(func.count())
        .select_from(Job)
        .outerjoin(JobScore, JobScore.id == latest_score_id_sq)
        .where(Job.merged_into_job_id.is_(None))
    )

    conditions = []
    if q and q.strip():
        cleaned_q = q.strip()
        term = f"%{cleaned_q.lower()}%"
        conditions.append(
            or_(
                func.lower(Job.title).like(term),
                func.lower(Job.description).like(term),
                func.lower(func.coalesce(Job.location_text, "")).like(term),
                Job.canonical_url.ilike(f"%{cleaned_q}%"),
            )
        )
    if status_filter and status_filter.strip():
        try:
            lc = JobLifecycleStatus(status_filter.strip().upper())
        except ValueError as exc:
            raise ValidationFailedError(f"Invalid job status {status_filter!r}.") from exc
        conditions.append(Job.lifecycle_status == lc)
    if disposition and disposition.strip():
        try:
            disp = Disposition(disposition.strip().upper())
        except ValueError as exc:
            raise ValidationFailedError(f"Invalid disposition {disposition!r}.") from exc
        conditions.append(JobScore.disposition == disp)
    if demand_type and demand_type.strip():
        try:
            dt = DemandType(demand_type.strip().upper())
        except ValueError as exc:
            raise ValidationFailedError(f"Invalid demand_type {demand_type!r}.") from exc
        conditions.append(Job.demand_type == dt)
    if country and country.strip():
        conditions.append(func.upper(func.coalesce(Job.country_code, "")) == country.strip().upper())
    if remote_status and remote_status.strip():
        try:
            rs = RemoteStatus(remote_status.strip().upper())
        except ValueError as exc:
            raise ValidationFailedError(f"Invalid remote_status {remote_status!r}.") from exc
        conditions.append(Job.remote_status == rs)
    if engagement_type and engagement_type.strip():
        try:
            et = EngagementType(engagement_type.strip().upper())
        except ValueError as exc:
            raise ValidationFailedError(f"Invalid engagement_type {engagement_type!r}.") from exc
        conditions.append(Job.engagement_type == et)
    if engagement_model and engagement_model.strip():
        try:
            em = EngagementModel(engagement_model.strip().upper())
        except ValueError as exc:
            raise ValidationFailedError(f"Invalid engagement_model {engagement_model!r}.") from exc
        conditions.append(Job.engagement_model == em)
    if eligibility_status and eligibility_status.strip():
        try:
            es = EligibilityStatus(eligibility_status.strip().upper())
        except ValueError as exc:
            raise ValidationFailedError(f"Invalid eligibility_status {eligibility_status!r}.") from exc
        conditions.append(Job.eligibility_status == es)
    if duration_bucket and duration_bucket.strip():
        try:
            db_bucket = DurationBucket(duration_bucket.strip().upper())
        except ValueError as exc:
            raise ValidationFailedError(f"Invalid duration_bucket {duration_bucket!r}.") from exc
        conditions.append(Job.duration_bucket == db_bucket)
    if contact_status and contact_status.strip():
        cleaned_cs = contact_status.strip().upper()
        if cleaned_cs == "UNKNOWN":
            conditions.append(Job.contact_status.is_(None))
        else:
            try:
                cs = ContactStatus(cleaned_cs)
            except ValueError as exc:
                raise ValidationFailedError(f"Invalid contact_status {contact_status!r}.") from exc
            conditions.append(Job.contact_status == cs)
    if source_id is not None:
        conditions.append(Job.primary_source_id == source_id)
    if min_score is not None:
        conditions.append(JobScore.total_score >= min_score)
    if max_score is not None:
        conditions.append(JobScore.total_score <= max_score)
    if created_after is not None:
        conditions.append(Job.created_at >= created_after)
    if created_before is not None:
        conditions.append(Job.created_at <= created_before)

    for cond in conditions:
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    total = int((await db.execute(count_stmt)).scalar_one() or 0)

    sort_col_map = {
        "discovered_at": Job.created_at,
        "created_at": Job.created_at,
        "total_score": JobScore.total_score,
        "title": Job.title,
        "last_verified_at": Job.last_verified_at,
    }
    sort_col = sort_col_map.get(sort_by.strip().lower(), Job.created_at)
    is_asc = sort_dir.strip().lower() == "asc"
    order_expr = sort_col.asc().nullslast() if is_asc else sort_col.desc().nullslast()

    offset = (page - 1) * page_size
    rows = (
        await db.execute(
            stmt.order_by(order_expr, Job.created_at.desc())
            .offset(offset)
            .limit(page_size)
        )
    ).all()

    items = [
        _serialize_job_summary(
            row[0],
            source_name=str(row[1] or "Unknown Source"),
            latest_score=row[2],
        )
        for row in rows
    ]
    return envelope(request, items, page=page, page_size=page_size, total=total)


@router.get("/{job_id}", response_model=ApiResponse[JobDetailData])
async def get_job_detail(
    request: Request,
    job_id: uuid.UUID,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Return full job detail with evidence, AI analyses, score breakdown, contacts, notes, and audit history."""
    job = await db.get(Job, job_id)
    if job is None:
        raise NotFoundError(f"Job {job_id} not found.")
    return envelope(request, await _build_job_detail(db, job))


@router.patch("/{job_id}/disposition", response_model=ApiResponse[JobDetailData])
async def override_job_disposition(
    request: Request,
    job_id: uuid.UUID,
    body: JobDispositionPatchRequest,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Manually override job disposition while preserving original JobScore untouched."""
    await QualificationService.override_disposition(
        db,
        job_id,
        disposition=Disposition(body.disposition),
        reason=body.reason,
        actor_id=operator.username,
        correlation_id=get_request_id(request),
        commit=True,
    )
    job = await db.get(Job, job_id)
    if job is None:
        raise NotFoundError(f"Job {job_id} not found.")
    return envelope(request, await _build_job_detail(db, job))


@router.post("/{job_id}/reanalyze", response_model=ApiResponse[JobReanalyzeResponseData])
async def reanalyze_job(
    request: Request,
    job_id: uuid.UUID,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    body: JobReanalyzeRequest | None = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> dict[str, Any]:
    """Enqueue an intentional new analysis version without mutating historical records."""
    lock_key: str | None = None
    if idempotency_key and idempotency_key.strip():
        lock_key = build_idempotency_key("reanalyze_job", str(job_id), idempotency_key.strip())
        acquired = await _idempotency.acquire(lock_key, ttl_seconds=300)
        if not acquired:
            raise ConflictError(
                "Duplicate reanalyze request detected for this Idempotency-Key.",
                details={"job_id": str(job_id)},
            )

    try:
        job = await db.get(Job, job_id)
        if job is None:
            raise NotFoundError(f"Job {job_id} not found.")

        req = body or JobReanalyzeRequest()
        target_status = (
            JobLifecycleStatus.DEEP_ANALYSIS_PENDING
            if req.analysis_kind == "DEEP_ANALYSIS"
            else JobLifecycleStatus.ANALYSIS_PENDING
        )
        reanalysis_ver = f"manual-{get_request_id(request) or uuid.uuid4()}"
        await transition_job_lifecycle(
            db,
            job,
            target_status,
            actor_type="OPERATOR",
            actor_id=operator.username,
            reason=(req.reason or "Manual reanalysis requested from dashboard.").strip(),
            reanalysis_version=reanalysis_ver,
            correlation_id=get_request_id(request),
        )
        if req.analysis_kind == "DEEP_ANALYSIS":
            await PriorityQueueService.enqueue_for_deep_analysis(db, job)
        await db.commit()
        return envelope(request, {"queued": True, "job_id": str(job.id)})
    except Exception:
        if lock_key is not None:
            await _idempotency.release(lock_key)
        raise


@router.post("/{job_id}/archive", response_model=ApiResponse[JobDetailData])
async def archive_job(
    request: Request,
    job_id: uuid.UUID,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    body: JobArchiveRequest | None = None,
) -> dict[str, Any]:
    """Archive a job record with an audited lifecycle transition."""
    job = await db.get(Job, job_id)
    if job is None:
        raise NotFoundError(f"Job {job_id} not found.")
    if job.lifecycle_status == JobLifecycleStatus.ARCHIVED:
        raise ConflictError("Job is already archived.")

    reason = (body.reason if body and body.reason else "Archived by operator.").strip()
    await transition_job_lifecycle(
        db,
        job,
        JobLifecycleStatus.ARCHIVED,
        actor_type="OPERATOR",
        actor_id=operator.username,
        reason=reason,
        correlation_id=get_request_id(request),
    )
    await db.commit()
    await db.refresh(job)
    return envelope(request, await _build_job_detail(db, job))


@router.get("/{job_id}/notes", response_model=ApiResponse[list[JobNoteData]])
async def list_job_notes(
    request: Request,
    job_id: uuid.UUID,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """List operator notes attached to a job."""
    job = await db.get(Job, job_id)
    if job is None:
        raise NotFoundError(f"Job {job_id} not found.")
    notes = list(
        (
            await db.execute(
                select(JobNote)
                .where(JobNote.job_id == job.id)
                .order_by(JobNote.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return envelope(request, [_serialize_note(n) for n in notes])


@router.post(
    "/{job_id}/notes",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[JobNoteData],
)
async def add_job_note(
    request: Request,
    job_id: uuid.UUID,
    body: JobNoteCreateRequest,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Attach an operator note to a job and persist an audit event."""
    job = await db.get(Job, job_id)
    if job is None:
        raise NotFoundError(f"Job {job_id} not found.")

    note = JobNote(
        job_id=job.id,
        author=operator.username,
        note_text=body.note_text,
    )
    db.add(note)
    await db.flush()
    await record_audit_event(
        db,
        actor_type="OPERATOR",
        actor_id=operator.username,
        action="ADD_JOB_NOTE",
        entity_type="job",
        entity_id=str(job.id),
        after_json={"note_id": str(note.id), "note_text": note.note_text[:200]},
        reason="Operator added job note.",
        correlation_id=get_request_id(request),
    )
    await db.commit()
    await db.refresh(note)
    return envelope(request, _serialize_note(note))


@router.get("/{job_id}/contacts", response_model=ApiResponse[list[JobContactData]])
async def list_job_contacts(
    request: Request,
    job_id: uuid.UUID,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """List contact discovery records associated with a job."""
    job = await db.get(Job, job_id)
    if job is None:
        raise NotFoundError(f"Job {job_id} not found.")
    contacts = list(
        (
            await session_contacts(db, job.id)
        )
    )
    return envelope(request, [_serialize_contact(c) for c in contacts])


async def session_contacts(session: AsyncSession, job_id: uuid.UUID) -> list[Contact]:
    return list(
        (
            await session.execute(
                select(Contact)
                .where(Contact.job_id == job_id)
                .order_by(Contact.created_at.desc())
            )
        )
        .scalars()
        .all()
    )


@router.post(
    "/{job_id}/contacts/{contact_id}/validate",
    response_model=ApiResponse[JobContactData],
)
async def validate_job_contact(
    request: Request,
    job_id: uuid.UUID,
    contact_id: uuid.UUID,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Re-validate a job contact against evidence provenance, syntax, MX, and suppression."""
    contact = await ContactService.validate_existing_contact(
        db,
        job_id,
        contact_id,
        actor_id=operator.username,
        correlation_id=get_request_id(request),
        commit=True,
    )
    return envelope(request, _serialize_contact(contact))


@router.post(
    "/{job_id}/draft",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[OutreachDraftData],
)
async def generate_job_draft(
    request: Request,
    job_id: uuid.UUID,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    body: JobDraftRequest | None = None,
) -> dict[str, Any]:
    """Manually trigger evidence-grounded outreach draft generation for a job."""
    job = await db.get(Job, job_id)
    if job is None:
        raise NotFoundError(f"Job {job_id} not found.")

    source = await db.get(Source, job.primary_source_id)
    if source is not None and is_platform_messaging_only_source(
        name=source.name,
        base_url=source.base_url,
        config_json=source.config_json,
    ):
        raise PolicyViolationError(
            "Source enforces platform_messaging_only policy; Gmail outreach drafting is not permitted.",
            code="CONTACT_NOT_GMAIL_READY",
        )

    req = body or JobDraftRequest()
    if req.contact_id is not None:
        contact = await db.get(Contact, req.contact_id)
        if contact is None or contact.job_id != job.id:
            raise NotFoundError(f"Contact {req.contact_id} not found for job {job_id}.")
    else:
        contact = (
            await db.execute(
                select(Contact)
                .where(
                    Contact.job_id == job.id,
                    Contact.contact_status == ContactStatus.GMAIL_READY,
                )
                .order_by(Contact.created_at.asc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if contact is None:
            raise PolicyViolationError(
                "Job has no GMAIL_READY contact available for outreach drafting.",
                code="CONTACT_NOT_GMAIL_READY",
            )

    evidences = list(
        (
            await db.execute(
                select(JobEvidence)
                .where(JobEvidence.job_id == job.id)
                .order_by(JobEvidence.observed_at.desc())
            )
        )
        .scalars()
        .all()
    )
    deep_analysis = (
        await db.execute(
            select(JobAnalysis)
            .where(
                JobAnalysis.job_id == job.id,
                JobAnalysis.analysis_kind == AnalysisKind.DEEP_ANALYSIS,
            )
            .order_by(JobAnalysis.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    pref_lang = (req.language or settings.language_preference or "en").strip().lower()
    target_lang = "vi" if pref_lang == "vi" else "en"

    gemini_client, redis_wrapper = _build_route_gemini_client(settings)
    drafter = OutreachDrafter(gemini_client, settings=settings)
    try:
        result = await drafter.generate_draft(
            db,
            job=job,
            contact=contact,
            evidences=evidences,
            language=target_lang,
            deep_analysis=deep_analysis,
            correlation_id=get_request_id(request),
            commit=True,
        )
    finally:
        if redis_wrapper is not None:
            with contextlib.suppress(Exception):
                await redis_wrapper.close()
    payload = await OutreachService.build_draft_payload(
        db,
        result.message,
        settings=settings,
        include_policy_gates=True,
    )
    return envelope(request, payload)
