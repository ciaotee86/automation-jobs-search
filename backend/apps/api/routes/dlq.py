"""Dead-Letter Queue (DLQ) inspection, retry, and discard endpoints."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.apps.api.deps import (
    get_current_operator,
    get_db,
    get_request_id,
    require_idempotency_key,
)
from backend.apps.api.schemas import (
    ApiResponse,
    DlqActionRequest,
    DlqDiscardRequest,
    DlqItemData,
    OperatorProfile,
    envelope,
)
from backend.core.errors import ConflictError
from backend.core.logging import get_logger, redact_secrets, redact_string
from backend.db.models import DlqItem, Job
from backend.db.models.enums import JobLifecycleStatus
from backend.modules.eligibility.lifecycle import (
    REANALYZABLE_SOURCE_STATES,
    transition_job_lifecycle,
)
from backend.modules.queueing.dlq import DlqService
from backend.modules.queueing.idempotency import IdempotencyHelper, build_idempotency_key
from backend.modules.queueing.priority_queue import PriorityQueueService
from backend.modules.queueing.worker import enqueue_task

router = APIRouter(prefix="/dlq", tags=["Dead-Letter Queue"])
logger = get_logger(__name__)
_idempotency = IdempotencyHelper()


def _serialize_dlq_item(item: Any) -> dict[str, Any]:
    return DlqItemData(
        id=item.id,
        queue_name=item.queue_name,
        task_name=item.task_name,
        entity_type=item.entity_type,
        entity_id=item.entity_id,
        idempotency_key=item.idempotency_key,
        payload_json=redact_secrets(item.payload_json) if isinstance(item.payload_json, dict) else {},
        error_code=item.error_code,
        error_message=redact_string(item.error_message) if item.error_message else None,
        retry_count=int(item.retry_count or 0),
        status=item.status,
        correlation_id=item.correlation_id,
        created_at=item.created_at,
        resolved_at=item.resolved_at,
        resolved_by=item.resolved_by,
    ).model_dump(mode="json")


@router.get("", response_model=ApiResponse[list[DlqItemData]])
async def list_dlq_items(
    request: Request,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    status: str | None = Query(default=None, max_length=32),
    entity_type: str | None = Query(default=None, max_length=64),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> dict:
    """List persisted DLQ items with server-side pagination."""
    offset = (page - 1) * page_size
    items, total = await DlqService.list_items(
        db,
        status=status,
        entity_type=entity_type,
        limit=page_size,
        offset=offset,
    )
    return envelope(
        request,
        [_serialize_dlq_item(item) for item in items],
        page=page,
        page_size=page_size,
        total=total,
    )


@router.post("/{dlq_id}/retry", response_model=ApiResponse[DlqItemData])
async def retry_dlq_item(
    request: Request,
    dlq_id: uuid.UUID,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    idempotency_key: Annotated[str, Depends(require_idempotency_key)],
    body: DlqActionRequest | None = None,
) -> dict:
    """Retry a DLQ item with idempotency protection and audit logging."""
    lock_key = build_idempotency_key("dlq_retry", str(dlq_id), idempotency_key)
    acquired = await _idempotency.acquire(lock_key, ttl_seconds=300)
    if not acquired:
        raise ConflictError(
            "Duplicate DLQ retry request detected for this Idempotency-Key.",
            details={"dlq_id": str(dlq_id)},
        )

    try:
        correlation_id = get_request_id(request)

        async def _enqueue_dlq_retry(dlq_item: DlqItem) -> None:
            task = (dlq_item.task_name or "").strip().lower()
            if dlq_item.entity_type == "job" and dlq_item.entity_id:
                try:
                    job_uuid = uuid.UUID(str(dlq_item.entity_id))
                except (ValueError, TypeError):
                    job_uuid = None
                if job_uuid is not None:
                    job = await db.get(Job, job_uuid)
                    if job is not None and job.lifecycle_status in REANALYZABLE_SOURCE_STATES:
                        if task in {"ai_initial_batch_analysis", "analyze_job_batch"}:
                            await transition_job_lifecycle(
                                db,
                                job,
                                JobLifecycleStatus.ANALYSIS_PENDING,
                                actor_type="OPERATOR",
                                actor_id=operator.username,
                                reason="Re-enqueued via DLQ retry.",
                                reanalysis_version=f"dlq-{dlq_item.id}",
                                correlation_id=correlation_id,
                            )
                        elif task == "deep_analysis":
                            await transition_job_lifecycle(
                                db,
                                job,
                                JobLifecycleStatus.DEEP_ANALYSIS_PENDING,
                                actor_type="OPERATOR",
                                actor_id=operator.username,
                                reason="Re-enqueued deep analysis via DLQ retry.",
                                reanalysis_version=f"dlq-{dlq_item.id}",
                                correlation_id=correlation_id,
                            )
                            await PriorityQueueService.enqueue_for_deep_analysis(db, job)

            try:
                await enqueue_task(
                    "run_dlq_retry_tick",
                    idempotency_key=f"dlq_retry_tick:{dlq_item.id}:{int(dlq_item.retry_count or 0) + 1}",
                )
            except Exception as enqueue_exc:
                logger.warning(
                    "ARQ enqueue skipped for DLQ retry; worker cron will pick up RETRYING item",
                    extra={"dlq_id": str(dlq_item.id), "error_type": type(enqueue_exc).__name__},
                )

        item = await DlqService.retry_item(
            db,
            dlq_id,
            actor_id=operator.username,
            reason=body.reason if body else None,
            correlation_id=correlation_id,
            enqueue_fn=_enqueue_dlq_retry,
        )
        return envelope(request, _serialize_dlq_item(item))
    except Exception:
        await _idempotency.release(lock_key)
        raise


@router.post("/{dlq_id}/discard", response_model=ApiResponse[DlqItemData])
async def discard_dlq_item(
    request: Request,
    dlq_id: uuid.UUID,
    body: DlqDiscardRequest,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """Discard a DLQ item with a required operator reason and audit trail."""
    item = await DlqService.discard_item(
        db,
        dlq_id,
        actor_id=operator.username,
        reason=body.reason,
        correlation_id=get_request_id(request),
    )
    return envelope(request, _serialize_dlq_item(item))
