"""Persistent Dead-Letter Queue (DLQ) service backed by PostgreSQL dlq_items."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import ConflictError, NotFoundError, ValidationFailedError
from backend.core.logging import get_correlation_id, get_logger, redact_secrets, redact_string
from backend.db.models import DlqItem
from backend.modules.audit.service import record_audit_event

logger = get_logger(__name__)

VALID_DLQ_STATUSES = frozenset({"PENDING", "RETRYING", "RESOLVED", "DISCARDED"})


class DlqService:
    """Reads, creates, retries, and discards persisted DlqItem records."""

    @staticmethod
    async def list_items(
        session: AsyncSession,
        *,
        status: str | None = None,
        entity_type: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[DlqItem], int]:
        stmt = select(DlqItem)
        count_stmt = select(func.count()).select_from(DlqItem)

        if status:
            normalized = status.strip().upper()
            if normalized not in VALID_DLQ_STATUSES:
                raise ValidationFailedError(
                    f"Invalid DLQ status {status!r}.",
                    details={"allowed_statuses": sorted(VALID_DLQ_STATUSES)},
                )
            stmt = stmt.where(DlqItem.status == normalized)
            count_stmt = count_stmt.where(DlqItem.status == normalized)
        if entity_type:
            normalized_type = entity_type.strip().lower()
            stmt = stmt.where(DlqItem.entity_type == normalized_type)
            count_stmt = count_stmt.where(DlqItem.entity_type == normalized_type)

        total_result = await session.execute(count_stmt)
        total = int(total_result.scalar_one() or 0)

        stmt = stmt.order_by(DlqItem.created_at.desc()).offset(offset).limit(limit)
        rows = await session.execute(stmt)
        return list(rows.scalars().all()), total

    @staticmethod
    async def get_item(session: AsyncSession, dlq_id: uuid.UUID) -> DlqItem:
        item = await session.get(DlqItem, dlq_id)
        if item is None:
            raise NotFoundError(f"DLQ item {dlq_id} not found.")
        return item

    @staticmethod
    async def enqueue_item(
        session: AsyncSession,
        *,
        task_name: str,
        payload: dict[str, Any],
        error_message: str,
        queue_name: str = "default",
        entity_type: str | None = None,
        entity_id: str | None = None,
        idempotency_key: str | None = None,
        error_code: str | None = None,
        retry_count: int = 0,
        correlation_id: str | None = None,
    ) -> DlqItem:
        """Persist a failed task into dlq_items after retry exhaustion."""
        safe_payload = redact_secrets(payload)
        safe_error = redact_string(error_message or "")[:2000]
        item = DlqItem(
            queue_name=queue_name,
            task_name=task_name,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id is not None else None,
            idempotency_key=idempotency_key,
            payload_json=safe_payload if isinstance(safe_payload, dict) else {"raw": safe_payload},
            error_code=error_code,
            error_message=safe_error,
            retry_count=max(0, int(retry_count)),
            status="PENDING",
            correlation_id=correlation_id or get_correlation_id(),
        )
        session.add(item)
        await session.flush()
        return item

    @staticmethod
    async def retry_item(
        session: AsyncSession,
        dlq_id: uuid.UUID,
        *,
        actor_id: str,
        reason: str | None = None,
        correlation_id: str | None = None,
        enqueue_fn: Callable[[DlqItem], Awaitable[Any]] | None = None,
    ) -> DlqItem:
        """Mark a DLQ item RETRYING, optionally re-enqueue it, and record an audit event."""
        item = await DlqService.get_item(session, dlq_id)
        current_status = item.status.upper()
        if current_status == "DISCARDED":
            raise ConflictError("Cannot retry a discarded DLQ item.")
        if current_status == "RESOLVED":
            raise ConflictError("Cannot retry an already resolved DLQ item.")

        before_snapshot = {"status": current_status, "retry_count": item.retry_count}

        if enqueue_fn is not None:
            await enqueue_fn(item)

        item.status = "RETRYING"
        item.retry_count = int(item.retry_count or 0) + 1
        item.resolved_by = actor_id
        item.resolved_at = datetime.now(timezone.utc)

        await session.flush()
        await record_audit_event(
            session,
            actor_type="OPERATOR",
            actor_id=actor_id,
            action="RETRY_DLQ",
            entity_type="dlq_item",
            entity_id=str(dlq_id),
            before_json=before_snapshot,
            after_json={"status": item.status, "retry_count": item.retry_count},
            reason=reason or "Manual DLQ retry requested by operator.",
            correlation_id=correlation_id,
        )
        await session.commit()
        await session.refresh(item)
        return item

    @staticmethod
    async def discard_item(
        session: AsyncSession,
        dlq_id: uuid.UUID,
        *,
        actor_id: str,
        reason: str,
        correlation_id: str | None = None,
    ) -> DlqItem:
        """Discard a DLQ item with an audit trail."""
        cleaned_reason = (reason or "").strip()
        if len(cleaned_reason) < 3:
            raise ValidationFailedError("A clear reason (min 3 characters) is required to discard a DLQ item.")

        item = await DlqService.get_item(session, dlq_id)
        current_status = item.status.upper()
        if current_status == "DISCARDED":
            raise ConflictError("DLQ item is already discarded.")

        before_snapshot = {"status": current_status, "retry_count": item.retry_count}
        item.status = "DISCARDED"
        item.resolved_by = actor_id
        item.resolved_at = datetime.now(timezone.utc)

        await session.flush()
        await record_audit_event(
            session,
            actor_type="OPERATOR",
            actor_id=actor_id,
            action="DISCARD_DLQ",
            entity_type="dlq_item",
            entity_id=str(dlq_id),
            before_json=before_snapshot,
            after_json={"status": item.status},
            reason=cleaned_reason,
            correlation_id=correlation_id,
        )
        await session.commit()
        await session.refresh(item)
        return item
