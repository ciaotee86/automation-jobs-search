"""Priority queue inspection and daily Deep-Analysis quota visibility route."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.apps.api.deps import get_current_operator, get_db
from backend.apps.api.schemas import (
    ApiResponse,
    OperatorProfile,
    PriorityQueueItemData,
    PriorityQueueResponseData,
    envelope,
)
from backend.core.config import Settings, get_settings
from backend.modules.queueing.priority_queue import PriorityQueueService

router = APIRouter(prefix="/priority-queue", tags=["Priority Queue"])


@router.get("", response_model=ApiResponse[PriorityQueueResponseData])
async def get_priority_queue(
    request: Request,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    status: str | None = Query(default=None, max_length=32),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> dict[str, Any]:
    """Return ranked priority queue entries and daily Deep-Analysis quota usage."""
    queue_page = await PriorityQueueService.list_queue(
        db,
        status=status,
        page=page,
        page_size=page_size,
        settings=settings,
    )

    items = [
        PriorityQueueItemData(
            id=entry.item.id,
            job_id=entry.item.job_id,
            job_title=entry.job_title,
            source_name=entry.source_name,
            priority_rank=int(entry.item.priority_rank),
            score_snapshot=float(entry.item.score_snapshot),
            evidence_confidence=float(entry.item.evidence_confidence),
            freshness_at=entry.item.freshness_at,
            status=entry.item.status,
            scheduled_at=entry.item.scheduled_at,
        )
        for entry in queue_page.entries
    ]
    payload = PriorityQueueResponseData(
        items=items,
        daily_quota_limit=queue_page.daily_quota_limit,
        daily_quota_used=queue_page.daily_quota_used,
        daily_quota_remaining=queue_page.daily_quota_remaining,
    ).model_dump(mode="json")

    return envelope(
        request,
        payload,
        page=page,
        page_size=page_size,
        total=queue_page.total,
    )
