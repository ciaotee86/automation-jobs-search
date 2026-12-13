"""Immutable audit trail persistence service for consequential domain actions."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.logging import get_correlation_id, get_logger, redact_secrets
from backend.db.models import AuditEvent
from backend.db.models import enums as db_enums

logger = get_logger(__name__)


def _coerce_actor_type(actor_type: str) -> Any:
    """Resolve actor_type string to the DB enum member if defined, else uppercase string."""
    normalized = actor_type.strip().upper()
    for enum_name in ("ActorType", "AuditActorType"):
        enum_cls = getattr(db_enums, enum_name, None)
        if enum_cls is not None:
            try:
                return enum_cls(normalized)
            except ValueError:
                try:
                    return enum_cls[normalized]
                except KeyError:
                    pass
    return normalized


async def record_audit_event(
    session: AsyncSession,
    *,
    actor_type: str,
    actor_id: str | None,
    action: str,
    entity_type: str,
    entity_id: str | uuid.UUID | None,
    before_json: dict[str, Any] | None = None,
    after_json: dict[str, Any] | None = None,
    reason: str | None = None,
    correlation_id: str | None = None,
    commit: bool = False,
) -> AuditEvent:
    """Persist an AuditEvent with automatic secret redaction on state snapshots."""
    resolved_correlation_id = correlation_id or get_correlation_id()
    resolved_actor_id = (actor_id or "system").strip() or "system"
    resolved_entity_id = str(entity_id) if entity_id is not None else "global"
    safe_before = redact_secrets(before_json) if before_json is not None else None
    safe_after = redact_secrets(after_json) if after_json is not None else None

    event = AuditEvent(
        actor_type=_coerce_actor_type(actor_type),
        actor_id=resolved_actor_id,
        action=action.strip().upper(),
        entity_type=entity_type.strip().lower(),
        entity_id=resolved_entity_id,
        before_json=safe_before,
        after_json=safe_after,
        reason=reason,
        correlation_id=resolved_correlation_id,
    )
    session.add(event)
    await session.flush()
    if commit:
        await session.commit()
        await session.refresh(event)

    logger.info(
        "Audit event recorded",
        extra={
            "entity_id": str(entity_id) if entity_id is not None else None,
            "action": event.action,
            "entity_type": event.entity_type,
            "actor_id": actor_id,
        },
    )
    return event


class AuditService:
    """Query and persistence facade for audit_events."""

    @staticmethod
    async def record(
        session: AsyncSession,
        *,
        actor_type: str,
        actor_id: str | None,
        action: str,
        entity_type: str,
        entity_id: str | uuid.UUID | None,
        before_json: dict[str, Any] | None = None,
        after_json: dict[str, Any] | None = None,
        reason: str | None = None,
        correlation_id: str | None = None,
        commit: bool = False,
    ) -> AuditEvent:
        return await record_audit_event(
            session,
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            before_json=before_json,
            after_json=after_json,
            reason=reason,
            correlation_id=correlation_id,
            commit=commit,
        )

    @staticmethod
    async def list_events(
        session: AsyncSession,
        *,
        actor_type: str | None = None,
        actor_id: str | None = None,
        action: str | None = None,
        entity_type: str | None = None,
        entity_id: str | None = None,
        correlation_id: str | None = None,
        created_after: datetime | None = None,
        created_before: datetime | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[AuditEvent], int]:
        stmt = select(AuditEvent)
        count_stmt = select(func.count()).select_from(AuditEvent)

        filters = []
        if actor_type:
            filters.append(AuditEvent.actor_type == _coerce_actor_type(actor_type))
        if actor_id:
            filters.append(AuditEvent.actor_id == actor_id)
        if action:
            filters.append(AuditEvent.action == action.strip().upper())
        if entity_type:
            filters.append(AuditEvent.entity_type == entity_type.strip().lower())
        if entity_id:
            filters.append(AuditEvent.entity_id == entity_id)
        if correlation_id:
            filters.append(AuditEvent.correlation_id == correlation_id)
        if created_after:
            filters.append(AuditEvent.created_at >= created_after)
        if created_before:
            filters.append(AuditEvent.created_at <= created_before)

        for condition in filters:
            stmt = stmt.where(condition)
            count_stmt = count_stmt.where(condition)

        total_result = await session.execute(count_stmt)
        total = int(total_result.scalar_one() or 0)

        stmt = stmt.order_by(AuditEvent.created_at.desc()).offset(offset).limit(limit)
        rows = await session.execute(stmt)
        return list(rows.scalars().all()), total
