"""Versioned Capability Matrix (L1-L4) CRUD endpoints."""

from __future__ import annotations

import re
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.apps.api.deps import get_current_operator, get_db, get_request_id
from backend.apps.api.schemas import (
    ApiResponse,
    CapabilityCreateRequest,
    CapabilityData,
    CapabilityLevelLiteral,
    CapabilityUpdateRequest,
    OperatorProfile,
    envelope,
)
from backend.core.errors import NotFoundError, ValidationFailedError
from backend.db.models import Capability
from backend.db.models.enums import CapabilityLevel
from backend.modules.audit.service import record_audit_event

router = APIRouter(prefix="/capabilities", tags=["Capabilities"])

_VERSION_RE = re.compile(r"^(v?)(\d+)$", re.IGNORECASE)


def _bump_version(current: str) -> str:
    cleaned = (current or "v1").strip()
    match = _VERSION_RE.match(cleaned)
    if match:
        prefix, num_str = match.groups()
        return f"{prefix or 'v'}{int(num_str) + 1}"
    return f"{cleaned}.1"


def _serialize_capability(cap: Capability) -> dict[str, Any]:
    level_str = cap.level.value if hasattr(cap.level, "value") else str(cap.level)
    return CapabilityData(
        id=cap.id,
        service_group=cap.service_group,
        capability_name=cap.capability_name,
        level=level_str,
        evidence_description=cap.evidence_description or "",
        limitations=cap.limitations or "",
        active=bool(cap.active),
        version=str(cap.version),
    ).model_dump(mode="json")


@router.get("", response_model=ApiResponse[list[CapabilityData]])
async def list_capabilities(
    request: Request,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    level: CapabilityLevelLiteral | None = Query(default=None),
    service_group: str | None = Query(default=None, max_length=128),
    active: bool | None = Query(default=None),
    version: str | None = Query(default=None, max_length=32),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
) -> dict:
    """List capability matrix entries with server-side filtering and pagination."""
    stmt = select(Capability)
    count_stmt = select(func.count()).select_from(Capability)

    if level is not None:
        coerced = CapabilityLevel(level)
        stmt = stmt.where(Capability.level == coerced)
        count_stmt = count_stmt.where(Capability.level == coerced)
    if service_group is not None and service_group.strip():
        stmt = stmt.where(Capability.service_group == service_group.strip())
        count_stmt = count_stmt.where(Capability.service_group == service_group.strip())
    if active is not None:
        stmt = stmt.where(Capability.active == active)
        count_stmt = count_stmt.where(Capability.active == active)
    if version is not None and version.strip():
        stmt = stmt.where(Capability.version == version.strip())
        count_stmt = count_stmt.where(Capability.version == version.strip())

    total = int((await db.execute(count_stmt)).scalar_one() or 0)
    offset = (page - 1) * page_size
    rows = list(
        (
            await db.execute(
                stmt.order_by(Capability.service_group.asc(), Capability.capability_name.asc())
                .offset(offset)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )
    items = [_serialize_capability(row) for row in rows]
    return envelope(request, items, page=page, page_size=page_size, total=total)


@router.post("", status_code=status.HTTP_201_CREATED, response_model=ApiResponse[CapabilityData])
async def create_capability(
    request: Request,
    body: CapabilityCreateRequest,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """Create a new capability entry with L1/L2 evidence validation and audit trail."""
    cap = Capability(
        service_group=body.service_group.strip(),
        capability_name=body.capability_name.strip(),
        level=CapabilityLevel(body.level),
        evidence_description=(body.evidence_description or "").strip(),
        limitations=(body.limitations or "").strip(),
        active=body.active,
        version=body.version.strip(),
    )
    db.add(cap)
    await db.flush()

    serialized = _serialize_capability(cap)
    await record_audit_event(
        db,
        actor_type="OPERATOR",
        actor_id=operator.username,
        action="CREATE_CAPABILITY",
        entity_type="capability",
        entity_id=str(cap.id),
        before_json=None,
        after_json=serialized,
        reason=body.reason,
        correlation_id=get_request_id(request),
    )
    await db.commit()
    await db.refresh(cap)
    return envelope(request, _serialize_capability(cap))


@router.patch("/{capability_id}", response_model=ApiResponse[CapabilityData])
async def update_capability(
    request: Request,
    capability_id: uuid.UUID,
    body: CapabilityUpdateRequest,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """Update a capability entry, bump its version, and persist an audit event."""
    cap = await db.get(Capability, capability_id)
    if cap is None:
        raise NotFoundError(f"Capability {capability_id} not found.")

    before_snapshot = _serialize_capability(cap)

    next_level = body.level if body.level is not None else before_snapshot["level"]
    next_evidence = (
        body.evidence_description.strip()
        if body.evidence_description is not None
        else cap.evidence_description
    )
    next_limitations = (
        body.limitations.strip() if body.limitations is not None else cap.limitations
    )

    if next_level in {"L1_PROVEN", "L2_AI_ASSISTED"}:
        if not next_evidence or not next_evidence.strip():
            raise ValidationFailedError(
                "evidence_description is required for L1_PROVEN and L2_AI_ASSISTED capabilities."
            )
        if not next_limitations or not next_limitations.strip():
            raise ValidationFailedError(
                "limitations is required for L1_PROVEN and L2_AI_ASSISTED capabilities."
            )

    if body.service_group is not None:
        cap.service_group = body.service_group.strip()
    if body.capability_name is not None:
        cap.capability_name = body.capability_name.strip()
    if body.level is not None:
        cap.level = CapabilityLevel(body.level)
    if body.evidence_description is not None:
        cap.evidence_description = next_evidence
    if body.limitations is not None:
        cap.limitations = next_limitations
    if body.active is not None:
        cap.active = body.active

    cap.version = _bump_version(cap.version)
    await db.flush()

    after_snapshot = _serialize_capability(cap)
    await record_audit_event(
        db,
        actor_type="OPERATOR",
        actor_id=operator.username,
        action="UPDATE_CAPABILITY",
        entity_type="capability",
        entity_id=str(cap.id),
        before_json=before_snapshot,
        after_json=after_snapshot,
        reason=body.reason,
        correlation_id=get_request_id(request),
    )
    await db.commit()
    await db.refresh(cap)
    return envelope(request, _serialize_capability(cap))
