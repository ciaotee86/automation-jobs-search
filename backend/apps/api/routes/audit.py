"""Audit event query endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.apps.api.deps import get_current_operator, get_db
from backend.apps.api.schemas import ApiResponse, AuditEventData, OperatorProfile, envelope
from backend.core.logging import redact_secrets
from backend.modules.audit.service import AuditService

router = APIRouter(prefix="/audit-events", tags=["Audit"])


def _serialize_event(event: Any) -> dict[str, Any]:
    raw_actor_type = getattr(event, "actor_type")
    actor_type_str = (
        raw_actor_type.value if hasattr(raw_actor_type, "value") else str(raw_actor_type)
    )
    return AuditEventData(
        id=event.id,
        actor_type=actor_type_str,
        actor_id=event.actor_id,
        action=event.action,
        entity_type=event.entity_type,
        entity_id=event.entity_id,
        before_json=redact_secrets(event.before_json) if event.before_json is not None else None,
        after_json=redact_secrets(event.after_json) if event.after_json is not None else None,
        reason=event.reason,
        correlation_id=event.correlation_id,
        created_at=event.created_at,
    ).model_dump(mode="json")


@router.get("", response_model=ApiResponse[list[AuditEventData]])
async def list_audit_events(
    request: Request,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    actor_type: str | None = Query(default=None, max_length=32),
    actor_id: str | None = Query(default=None, max_length=128),
    action: str | None = Query(default=None, max_length=128),
    entity_type: str | None = Query(default=None, max_length=64),
    entity_id: str | None = Query(default=None, max_length=128),
    correlation_id: str | None = Query(default=None, max_length=128),
    created_after: datetime | None = Query(default=None),
    created_before: datetime | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> dict:
    """List immutable audit events with server-side filters and pagination."""
    offset = (page - 1) * page_size
    events, total = await AuditService.list_events(
        db,
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        correlation_id=correlation_id,
        created_after=created_after,
        created_before=created_before,
        limit=page_size,
        offset=offset,
    )
    return envelope(
        request,
        [_serialize_event(ev) for ev in events],
        page=page,
        page_size=page_size,
        total=total,
    )
