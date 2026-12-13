"""Central suppression list CRUD and audited deactivation routes."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.apps.api.deps import get_current_operator, get_db, get_request_id
from backend.apps.api.schemas import (
    ApiResponse,
    OperatorProfile,
    SuppressionCreateRequest,
    SuppressionDeactivateRequest,
    SuppressionEntryData,
    envelope,
)
from backend.db.models.outreach import SuppressionEntry
from backend.modules.contacts.suppression import SuppressionService

router = APIRouter(prefix="/suppressions", tags=["Suppressions"])


def _serialize_suppression(entry: SuppressionEntry) -> dict[str, Any]:
    return SuppressionEntryData(
        id=entry.id,
        email_normalized=entry.email_normalized,
        domain=entry.domain,
        reason=entry.reason,
        source=entry.source,
        active=bool(entry.active),
        created_at=entry.created_at,
        updated_at=entry.updated_at,
    ).model_dump(mode="json")


@router.get("", response_model=ApiResponse[list[SuppressionEntryData]])
async def list_suppressions(
    request: Request,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    active: bool | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> dict[str, Any]:
    """List suppression entries with optional active filter and search query."""
    rows, total = await SuppressionService.list_suppressions(
        db,
        active=active,
        q=q,
        page=page,
        page_size=page_size,
    )
    return envelope(
        request,
        [_serialize_suppression(r) for r in rows],
        page=page,
        page_size=page_size,
        total=total,
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[SuppressionEntryData],
)
async def create_suppression(
    request: Request,
    body: SuppressionCreateRequest,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Add an email or domain to the active suppression list with audit logging."""
    entry = await SuppressionService.create_suppression(
        db,
        email=body.email,
        domain=body.domain,
        reason=body.reason,
        source=body.source,
        actor_type="OPERATOR",
        actor_id=operator.username,
        correlation_id=get_request_id(request),
        commit=True,
    )
    return envelope(request, _serialize_suppression(entry))


@router.post(
    "/{suppression_id}/deactivate",
    response_model=ApiResponse[SuppressionEntryData],
)
async def deactivate_suppression(
    request: Request,
    suppression_id: uuid.UUID,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    body: SuppressionDeactivateRequest | None = None,
) -> dict[str, Any]:
    """Deactivate a suppression entry with an immutable audit event."""
    entry = await SuppressionService.deactivate_suppression(
        db,
        suppression_id,
        actor_id=operator.username,
        reason=body.reason if body else None,
        correlation_id=get_request_id(request),
        commit=True,
    )
    return envelope(request, _serialize_suppression(entry))
