"""Outreach drafts, approval workflow, fail-closed send gate, pause, and events routes."""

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
    OperatorProfile,
    OutreachApproveRequest,
    OutreachDraftData,
    OutreachDraftUpdateRequest,
    OutreachEventData,
    OutreachPauseRequest,
    OutreachPauseResponseData,
    OutreachRejectRequest,
    envelope,
)
from backend.core.config import Settings, get_settings
from backend.modules.outreach.service import OutreachService

router = APIRouter(prefix="/outreach", tags=["Outreach"])


@router.get("/drafts", response_model=ApiResponse[list[OutreachDraftData]])
async def list_outreach_drafts(
    request: Request,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    tab: str | None = Query(default=None, max_length=32),
    status: str | None = Query(default=None, max_length=32),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> dict[str, Any]:
    """List outreach drafts by tab or status with policy gate diagnostics."""
    rows, total = await OutreachService.list_drafts(
        db,
        tab=tab,
        status=status,
        page=page,
        page_size=page_size,
    )
    items = await OutreachService.build_draft_payloads(
        db, rows, settings=settings, include_policy_gates=True
    )
    return envelope(request, items, page=page, page_size=page_size, total=total)


@router.get("/drafts/{draft_id}", response_model=ApiResponse[OutreachDraftData])
async def get_outreach_draft(
    request: Request,
    draft_id: uuid.UUID,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """Retrieve a single outreach draft with evidence snippets and all 13 policy gates."""
    draft = await OutreachService.get_draft(db, draft_id)
    payload = await OutreachService.build_draft_payload(
        db, draft, settings=settings, include_policy_gates=True
    )
    return envelope(request, payload)


@router.patch("/drafts/{draft_id}", response_model=ApiResponse[OutreachDraftData])
async def update_outreach_draft(
    request: Request,
    draft_id: uuid.UUID,
    body: OutreachDraftUpdateRequest,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """Edit draft subject/body, recompute SHA-256 hash, and invalidate prior APPROVED -> DRAFT."""
    draft = await OutreachService.update_draft(
        db,
        draft_id,
        subject=body.subject,
        body_text=body.body_text,
        actor_id=operator.username,
        correlation_id=get_request_id(request),
        commit=True,
    )
    payload = await OutreachService.build_draft_payload(
        db, draft, settings=settings, include_policy_gates=True
    )
    return envelope(request, payload)


@router.post("/drafts/{draft_id}/approve", response_model=ApiResponse[OutreachDraftData])
async def approve_outreach_draft(
    request: Request,
    draft_id: uuid.UUID,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    body: OutreachApproveRequest | None = None,
) -> dict[str, Any]:
    """Approve an outreach draft and lock its SHA-256 approval_version_hash."""
    draft = await OutreachService.approve_draft(
        db,
        draft_id,
        actor_id=operator.username,
        reason=body.reason if body else None,
        correlation_id=get_request_id(request),
        commit=True,
    )
    payload = await OutreachService.build_draft_payload(
        db, draft, settings=settings, include_policy_gates=True
    )
    return envelope(request, payload)


@router.post("/drafts/{draft_id}/reject", response_model=ApiResponse[OutreachDraftData])
async def reject_outreach_draft(
    request: Request,
    draft_id: uuid.UUID,
    body: OutreachRejectRequest,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """Reject and cancel an outreach draft with a required audit reason."""
    draft = await OutreachService.reject_draft(
        db,
        draft_id,
        actor_id=operator.username,
        reason=body.reason,
        correlation_id=get_request_id(request),
        commit=True,
    )
    payload = await OutreachService.build_draft_payload(
        db, draft, settings=settings, include_policy_gates=True
    )
    return envelope(request, payload)


@router.post("/drafts/{draft_id}/send", response_model=ApiResponse[OutreachDraftData])
async def send_outreach_draft(
    request: Request,
    draft_id: uuid.UUID,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    idempotency_key: Annotated[str, Depends(require_idempotency_key)],
) -> dict[str, Any]:
    """Send an outreach draft only if all 13 fail-closed OutreachPolicyGate checks pass."""
    draft = await OutreachService.send_draft(
        db,
        draft_id,
        idempotency_key=idempotency_key,
        actor_id=operator.username,
        settings=settings,
        correlation_id=get_request_id(request),
        commit=True,
    )
    payload = await OutreachService.build_draft_payload(
        db, draft, settings=settings, include_policy_gates=True
    )
    return envelope(request, payload)


@router.post("/pause", response_model=ApiResponse[OutreachPauseResponseData])
async def pause_outreach_route(
    request: Request,
    body: OutreachPauseRequest,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """Toggle global outreach pause kill switch (fail closed in Shadow Mode)."""
    paused = await OutreachService.pause_outreach(
        db,
        paused=body.paused,
        reason=body.reason,
        actor_id=operator.username,
        settings=settings,
        correlation_id=get_request_id(request),
        commit=True,
    )
    return envelope(request, {"paused": paused})


@router.get("/events", response_model=ApiResponse[list[OutreachEventData]])
async def list_outreach_events(
    request: Request,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    draft_id: uuid.UUID | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> dict[str, Any]:
    """List audited outreach lifecycle events."""
    items, total = await OutreachService.list_events(
        db,
        draft_id=draft_id,
        page=page,
        page_size=page_size,
    )
    return envelope(request, items, page=page, page_size=page_size, total=total)
