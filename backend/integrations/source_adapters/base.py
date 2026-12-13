"""Abstract source adapter contract and normalized DTO models."""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field, field_validator


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class AdapterItemDTO(BaseModel):
    """Normalized candidate job payload emitted by every SourceAdapter."""

    source_key: str = Field(min_length=1, max_length=512)
    source_url: str = Field(min_length=1)
    retrieved_at: datetime
    title: str = Field(min_length=1)
    description: str = ""
    location_text: str | None = None
    published_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    raw_payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("retrieved_at", mode="after")
    @classmethod
    def _utc_retrieved_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    @field_validator("published_at", mode="after")
    @classmethod
    def _utc_published_at(cls, value: datetime | None) -> datetime | None:
        return _ensure_utc(value)


class FetchPageError(BaseModel):
    """Partial or page-level error captured without discarding successful items."""

    item_key: str | None = None
    error_code: str = Field(min_length=1, max_length=64)
    message: str
    retryable: bool = False


class RateLimitState(BaseModel):
    """Current rate-limit state reported by a source adapter."""

    requests_per_minute: int | None = None
    remaining: int | None = None
    reset_at: datetime | None = None
    throttled: bool = False


class SourceHealthCheckResult(BaseModel):
    """Adapter operational health-check output."""

    healthy: bool
    status: str = "healthy"
    detail: str | None = None
    checked_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class FetchPageResult(BaseModel):
    """Paginated batch returned by SourceAdapter.fetch_page."""

    items: list[AdapterItemDTO] = Field(default_factory=list)
    next_cursor: str | None = None
    has_more: bool = False
    errors: list[FetchPageError] = Field(default_factory=list)
    rate_limit: RateLimitState | None = None


class SourceAdapter(ABC):
    """Base contract for permitted external job source adapters.

    Adapters retrieve and normalize raw listing structure only; they must never
    decide qualification, scoring, or outreach eligibility.
    """

    def __init__(
        self,
        *,
        source_id: str | uuid.UUID | None = None,
        base_url: str = "",
        config: dict[str, Any] | None = None,
    ) -> None:
        self.source_id = str(source_id) if source_id is not None else None
        self.base_url = base_url
        self.config: dict[str, Any] = dict(config or {})

    @abstractmethod
    async def validate_config(self) -> None:
        """Validate non-secret adapter configuration and outbound URLs."""

    @abstractmethod
    async def health_check(self) -> SourceHealthCheckResult:
        """Check whether the source endpoint/fixture is reachable and healthy."""

    @abstractmethod
    async def fetch_page(
        self,
        cursor: str | None = None,
        since: datetime | None = None,
        limit: int = 25,
    ) -> FetchPageResult:
        """Fetch a single paginated slice of listings."""

    @abstractmethod
    def normalize(self, raw_item: dict[str, Any]) -> AdapterItemDTO:
        """Normalize a raw source-specific item into an AdapterItemDTO."""

    @abstractmethod
    async def get_rate_limit_state(self) -> RateLimitState:
        """Return current rate-limit telemetry for the adapter."""

    @abstractmethod
    async def close(self) -> None:
        """Release underlying HTTP clients or resources cleanly."""
