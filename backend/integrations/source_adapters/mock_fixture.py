"""Deterministic paginated mock fixture adapter for local dev and automated testing."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from backend.core.errors import ValidationFailedError
from backend.integrations.source_adapters.base import (
    AdapterItemDTO,
    FetchPageError,
    FetchPageResult,
    RateLimitState,
    SourceAdapter,
    SourceHealthCheckResult,
)
from backend.integrations.source_adapters.ssrf import validate_outbound_url

_DEFAULT_FIXTURES: list[dict[str, Any]] = [
    {
        "id": "fixture-001",
        "url": "https://fixtures.example.com/jobs/fixture-001?utm_source=feed",
        "title": "FastAPI + PostgreSQL Webhook Integration (Short-Term Contract)",
        "description": (
            "Looking for a freelance backend engineer for a 3-week remote project "
            "to build an async webhook bridge. Budget: $1500 USD."
        ),
        "location": "United States",
        "published_at": "2026-12-10T10:00:00Z",
        "metadata": {"country_code": "US", "budget_min": 1500, "budget_max": 1500, "budget_currency": "USD"},
    },
    {
        "id": "fixture-002",
        "url": "https://fixtures.example.com/jobs/fixture-002",
        "title": "Next.js Dashboard Bugfix and API Wiring",
        "description": (
            "Short-term freelance task (5 days, fully remote) to fix TypeScript state issues. "
            "Contact: ops@acme-fixture.example"
        ),
        "location": "Canada",
        "published_at": "2026-12-11T12:30:00Z",
        "metadata": {"country_code": "CA"},
    },
    {
        "id": "fixture-003",
        "url": "https://fixtures.example.com/jobs/fixture-003",
        "title": "Senior Backend Engineer (Full-Time Onsite)",
        "description": "Permanent full-time onsite role in Tokyo, Japan. Relocation required.",
        "location": "Japan",
        "published_at": "2026-12-12T08:00:00Z",
        "metadata": {"country_code": "JP"},
    },
]


class MockFixtureAdapter(SourceAdapter):
    """Deterministic fixture-backed SourceAdapter with pagination and partial-error simulation."""

    def __init__(
        self,
        *,
        source_id: str | uuid.UUID | None = None,
        base_url: str = "https://fixtures.example.com",
        config: dict[str, Any] | None = None,
        items: list[dict[str, Any]] | None = None,
        partial_error_mode: bool = False,
        rate_limit_rpm: int = 60,
    ) -> None:
        super().__init__(source_id=source_id, base_url=base_url, config=config)
        cfg = self.config
        configured_items = items if items is not None else cfg.get("fixtures") or cfg.get("items")
        self._items: list[dict[str, Any]] = (
            [dict(row) for row in configured_items]
            if isinstance(configured_items, list)
            else [dict(row) for row in _DEFAULT_FIXTURES]
        )
        self.partial_error_mode: bool = bool(partial_error_mode or cfg.get("partial_error_mode", False))
        self._rate_limit_rpm: int = int(cfg.get("rate_limit_rpm", rate_limit_rpm))
        self._requests_made: int = 0
        self._closed: bool = False

    async def validate_config(self) -> None:
        if self.base_url:
            validate_outbound_url(self.base_url)
        if not isinstance(self._items, list):
            raise ValidationFailedError("MockFixtureAdapter items must be a list.")

    async def health_check(self) -> SourceHealthCheckResult:
        return SourceHealthCheckResult(
            healthy=not self._closed,
            status="healthy" if not self._closed else "closed",
            detail=f"{len(self._items)} fixture items ready",
        )

    def normalize(self, raw_item: dict[str, Any]) -> AdapterItemDTO:
        if raw_item.get("simulate_error"):
            raise ValueError(str(raw_item.get("error_message") or "Simulated fixture item error"))

        source_key = str(
            raw_item.get("source_key") or raw_item.get("id") or raw_item.get("external_id") or ""
        ).strip()
        if not source_key:
            raise ValueError("Fixture item is missing required 'source_key' or 'id'.")

        raw_url = str(raw_item.get("source_url") or raw_item.get("url") or "").strip()
        if not raw_url:
            raise ValueError(f"Fixture item '{source_key}' is missing 'source_url'.")
        validated_url = validate_outbound_url(raw_url)

        title = str(raw_item.get("title") or "").strip()
        if not title:
            raise ValueError(f"Fixture item '{source_key}' is missing 'title'.")

        description = str(raw_item.get("description") or "")
        location_raw = raw_item.get("location_text") if "location_text" in raw_item else raw_item.get("location")
        location_text = str(location_raw).strip() if location_raw is not None else None

        published_raw = raw_item.get("published_at")
        published_at: datetime | None = None
        if isinstance(published_raw, datetime):
            published_at = published_raw
        elif isinstance(published_raw, str) and published_raw.strip():
            published_at = datetime.fromisoformat(published_raw.strip().replace("Z", "+00:00"))

        retrieved_raw = raw_item.get("retrieved_at")
        if isinstance(retrieved_raw, datetime):
            retrieved_at = retrieved_raw
        elif isinstance(retrieved_raw, str) and retrieved_raw.strip():
            retrieved_at = datetime.fromisoformat(retrieved_raw.strip().replace("Z", "+00:00"))
        else:
            retrieved_at = datetime.now(timezone.utc)

        metadata = raw_item.get("metadata")
        meta_dict = dict(metadata) if isinstance(metadata, dict) else {}

        return AdapterItemDTO(
            source_key=source_key,
            source_url=validated_url,
            retrieved_at=retrieved_at,
            title=title,
            description=description,
            location_text=location_text,
            published_at=published_at,
            metadata=meta_dict,
            raw_payload=dict(raw_item),
        )

    async def fetch_page(
        self,
        cursor: str | None = None,
        since: datetime | None = None,
        limit: int = 25,
    ) -> FetchPageResult:
        if self._closed:
            raise ValidationFailedError("MockFixtureAdapter is closed.")
        if limit < 1:
            raise ValidationFailedError("Pagination limit must be >= 1.")

        offset = 0
        if cursor is not None and cursor.strip() != "":
            try:
                offset = int(cursor.strip())
            except ValueError as exc:
                raise ValidationFailedError(f"Invalid fixture cursor '{cursor}'.") from exc
            if offset < 0:
                raise ValidationFailedError("Fixture cursor must be non-negative.")

        self._requests_made += 1

        filtered_items = self._items
        if since is not None:
            since_utc = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
            kept: list[dict[str, Any]] = []
            for row in self._items:
                pub = row.get("published_at")
                if pub is None:
                    kept.append(row)
                    continue
                if isinstance(pub, str):
                    pub_dt = datetime.fromisoformat(pub.strip().replace("Z", "+00:00"))
                elif isinstance(pub, datetime):
                    pub_dt = pub if pub.tzinfo else pub.replace(tzinfo=timezone.utc)
                else:
                    kept.append(row)
                    continue
                if pub_dt >= since_utc:
                    kept.append(row)
            filtered_items = kept

        slice_items = filtered_items[offset : offset + limit]
        normalized: list[AdapterItemDTO] = []
        errors: list[FetchPageError] = []

        for idx, raw_item in enumerate(slice_items):
            item_key = str(raw_item.get("source_key") or raw_item.get("id") or f"index-{offset + idx}")
            try:
                normalized.append(self.normalize(raw_item))
            except Exception as exc:
                errors.append(
                    FetchPageError(
                        item_key=item_key,
                        error_code="ITEM_NORMALIZE_ERROR",
                        message=str(exc),
                        retryable=False,
                    )
                )

        if self.partial_error_mode and offset == 0 and not errors:
            errors.append(
                FetchPageError(
                    item_key=None,
                    error_code="PARTIAL_PAGE_WARNING",
                    message="Simulated partial source failure while preserving valid records.",
                    retryable=True,
                )
            )

        next_offset = offset + len(slice_items)
        has_more = next_offset < len(filtered_items)
        next_cursor = str(next_offset) if has_more else None

        return FetchPageResult(
            items=normalized,
            next_cursor=next_cursor,
            has_more=has_more,
            errors=errors,
            rate_limit=await self.get_rate_limit_state(),
        )

    async def get_rate_limit_state(self) -> RateLimitState:
        remaining = max(0, self._rate_limit_rpm - self._requests_made)
        return RateLimitState(
            requests_per_minute=self._rate_limit_rpm,
            remaining=remaining,
            throttled=remaining == 0,
        )

    async def close(self) -> None:
        self._closed = True
