"""Immutable raw payload capture store with SHA-256 content hashing and retention expiry."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings, get_settings
from backend.core.errors import ValidationFailedError
from backend.db.base import utc_now
from backend.db.models import RawRecord


def compute_content_hash(
    payload_json: dict[str, Any] | None = None,
    payload_text: str | None = None,
) -> str:
    """Compute a deterministic SHA-256 hex digest for an immutable raw capture."""
    parts: list[str] = []
    if payload_json is not None:
        parts.append(
            json.dumps(
                payload_json,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                default=str,
            )
        )
    if payload_text is not None:
        parts.append(payload_text)
    canonical = "\n".join(parts)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def calculate_retention_expires_at(
    retrieved_at: datetime,
    retention_days: int,
) -> datetime:
    """Calculate UTC retention expiry timestamp from retrieval time and retention_days."""
    if retention_days < 1:
        raise ValidationFailedError(
            "retention_days must be at least 1.",
            details={"retention_days": retention_days},
        )
    utc_retrieved = (
        retrieved_at.replace(tzinfo=timezone.utc)
        if retrieved_at.tzinfo is None
        else retrieved_at.astimezone(timezone.utc)
    )
    return utc_retrieved + timedelta(days=int(retention_days))


class RawCaptureResult(BaseModel):
    """Result returned by RawStore.persist_raw_record."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    record: RawRecord
    created: bool


class RawStore:
    """Persists immutable raw source captures before normalization or AI processing."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings

    def _resolve_retention_days(self, retention_days: int | None) -> int:
        if retention_days is not None:
            return int(retention_days)
        cfg = self._settings or get_settings()
        return int(cfg.raw_retention_days)

    async def persist_raw_record(
        self,
        session: AsyncSession,
        *,
        source_id: uuid.UUID,
        source_url: str,
        source_run_id: uuid.UUID | None = None,
        external_id: str | None = None,
        retrieved_at: datetime | None = None,
        payload_json: dict[str, Any] | None = None,
        payload_text: str | None = None,
        retention_days: int | None = None,
    ) -> RawCaptureResult:
        """Persist an immutable RawRecord; returns existing record untouched on replay."""
        cleaned_url = source_url.strip()
        if not cleaned_url:
            raise ValidationFailedError("source_url is required to persist a RawRecord.")

        cleaned_external_id = external_id.strip() if external_id and external_id.strip() else None
        captured_at = retrieved_at or utc_now()
        if captured_at.tzinfo is None:
            captured_at = captured_at.replace(tzinfo=timezone.utc)
        else:
            captured_at = captured_at.astimezone(timezone.utc)

        content_hash = compute_content_hash(payload_json=payload_json, payload_text=payload_text)
        days = self._resolve_retention_days(retention_days)
        expires_at = calculate_retention_expires_at(captured_at, days)

        if cleaned_external_id is not None:
            existing = (
                await session.execute(
                    select(RawRecord).where(
                        RawRecord.source_id == source_id,
                        RawRecord.external_id == cleaned_external_id,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                return RawCaptureResult(record=existing, created=False)
        else:
            existing = (
                await session.execute(
                    select(RawRecord).where(
                        RawRecord.source_id == source_id,
                        RawRecord.content_hash == content_hash,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                return RawCaptureResult(record=existing, created=False)

        record = RawRecord(
            source_id=source_id,
            source_run_id=source_run_id,
            external_id=cleaned_external_id,
            source_url=cleaned_url,
            retrieved_at=captured_at,
            content_hash=content_hash,
            payload_json=dict(payload_json) if payload_json is not None else None,
            payload_text=payload_text,
            retention_expires_at=expires_at,
        )
        try:
            async with session.begin_nested():
                session.add(record)
                await session.flush()
            await session.refresh(record)
            return RawCaptureResult(record=record, created=True)
        except IntegrityError:
            if cleaned_external_id is not None:
                existing = (
                    await session.execute(
                        select(RawRecord).where(
                            RawRecord.source_id == source_id,
                            RawRecord.external_id == cleaned_external_id,
                        )
                    )
                ).scalar_one_or_none()
            else:
                existing = (
                    await session.execute(
                        select(RawRecord).where(
                            RawRecord.source_id == source_id,
                            RawRecord.content_hash == content_hash,
                        )
                    )
                ).scalar_one_or_none()
            if existing is not None:
                return RawCaptureResult(record=existing, created=False)
            raise
