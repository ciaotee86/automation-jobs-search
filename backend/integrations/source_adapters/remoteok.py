"""RemoteOK JSON API source adapter with strict SSRF guards and offset pagination."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

import httpx

from backend.core.errors import ValidationFailedError
from backend.integrations.source_adapters.base import (
    AdapterItemDTO,
    FetchPageError,
    FetchPageResult,
    RateLimitState,
    SourceAdapter,
    SourceHealthCheckResult,
)
from backend.integrations.source_adapters.ssrf import (
    create_ssrf_safe_async_client,
    validate_outbound_url,
    validate_outbound_url_strict,
)

_DEFAULT_REMOTEOK_URL = "https://remoteok.com/api"
_DEFAULT_USER_AGENT = "ITFreelanceJobHunter/1.0"


def _parse_remoteok_datetime(raw_item: dict[str, Any]) -> datetime | None:
    for key in ("date", "published_at", "created_at"):
        val = raw_item.get(key)
        if isinstance(val, datetime):
            return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
        if isinstance(val, str) and val.strip():
            cleaned = val.strip()
            if cleaned.endswith(("Z", "z")):
                cleaned = cleaned[:-1] + "+00:00"
            try:
                parsed = datetime.fromisoformat(cleaned)
                return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
            except ValueError:
                continue

    epoch_val = raw_item.get("epoch")
    if epoch_val is not None and epoch_val != "":
        try:
            return datetime.fromtimestamp(float(epoch_val), tz=timezone.utc)
        except (TypeError, ValueError, OSError):
            return None
    return None


def _parse_positive_salary(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        num = float(value)
        return num if num > 0 else None
    except (TypeError, ValueError):
        return None


class RemoteOKAdapter(SourceAdapter):
    """SourceAdapter for the public RemoteOK JSON jobs API."""

    def __init__(
        self,
        *,
        source_id: str | uuid.UUID | None = None,
        base_url: str = _DEFAULT_REMOTEOK_URL,
        config: dict[str, Any] | None = None,
        http_client: httpx.AsyncClient | None = None,
        rate_limit_rpm: int = 30,
    ) -> None:
        super().__init__(source_id=source_id, base_url=base_url, config=config)
        self._http_client = http_client
        self._owned_client: httpx.AsyncClient | None = None
        self._rate_limit_rpm: int = max(1, int(self.config.get("rate_limit_rpm", rate_limit_rpm)))
        self._requests_made: int = 0
        self._remaining: int | None = None
        self._reset_at: datetime | None = None
        self._throttled: bool = False
        self._closed: bool = False
        self._cached_raw_items: list[dict[str, Any]] | None = None

    def _effective_url(self) -> str:
        return (self.base_url or "").strip() or _DEFAULT_REMOTEOK_URL

    def _get_client(self) -> httpx.AsyncClient:
        if self._http_client is not None:
            return self._http_client
        if self._owned_client is None:
            self._owned_client = create_ssrf_safe_async_client(
                timeout=15.0,
                allow_http=False,
                headers={"User-Agent": _DEFAULT_USER_AGENT, "Accept": "application/json"},
            )
        return self._owned_client

    def _update_rate_limit_headers(self, response: httpx.Response) -> None:
        self._throttled = response.status_code == 429
        raw_remaining = response.headers.get("X-RateLimit-Remaining")
        if raw_remaining is not None:
            try:
                self._remaining = max(0, int(raw_remaining))
            except ValueError:
                pass
        raw_reset = response.headers.get("X-RateLimit-Reset")
        if raw_reset is not None:
            try:
                self._reset_at = datetime.fromtimestamp(float(raw_reset), tz=timezone.utc)
            except (ValueError, OSError):
                pass

    async def validate_config(self) -> None:
        validate_outbound_url_strict(self._effective_url(), allow_http=False)

    async def health_check(self) -> SourceHealthCheckResult:
        if self._closed:
            return SourceHealthCheckResult(
                healthy=False,
                status="closed",
                detail="RemoteOKAdapter is closed.",
            )
        try:
            await self.validate_config()
            resp = await self._get_client().get(self._effective_url())
            self._update_rate_limit_headers(resp)
            resp.raise_for_status()
            return SourceHealthCheckResult(
                healthy=True,
                status="healthy",
                detail=f"RemoteOK API reachable (HTTP {resp.status_code})",
            )
        except Exception as exc:
            return SourceHealthCheckResult(
                healthy=False,
                status="unhealthy",
                detail=f"{type(exc).__name__}: {exc}",
            )

    def normalize(self, raw_item: dict[str, Any]) -> AdapterItemDTO:
        source_key = str(raw_item.get("id") or raw_item.get("slug") or "").strip()
        if not source_key:
            raise ValueError("RemoteOK item is missing required 'id' or 'slug'.")

        title = str(raw_item.get("position") or raw_item.get("title") or "").strip()
        if not title:
            raise ValueError(f"RemoteOK item '{source_key}' is missing 'position'.")

        raw_url = str(raw_item.get("url") or raw_item.get("apply_url") or "").strip()
        if raw_url.startswith("/"):
            parsed_base = urlsplit(self._effective_url())
            raw_url = f"{parsed_base.scheme}://{parsed_base.netloc}{raw_url}"
        if not raw_url:
            raise ValueError(f"RemoteOK item '{source_key}' is missing 'url'.")
        validated_url = validate_outbound_url(raw_url, allow_http=False)

        description = str(raw_item.get("description") or "")
        location_raw = raw_item.get("location")
        location_text = (
            str(location_raw).strip() or None if location_raw is not None else None
        )
        published_at = _parse_remoteok_datetime(raw_item)

        metadata: dict[str, Any] = {}
        if raw_item.get("company"):
            metadata["company"] = str(raw_item["company"]).strip()
        if isinstance(raw_item.get("tags"), list):
            metadata["tags"] = [str(tag).strip() for tag in raw_item["tags"] if str(tag).strip()]

        sal_min = _parse_positive_salary(raw_item.get("salary_min"))
        sal_max = _parse_positive_salary(raw_item.get("salary_max"))
        if sal_min is not None:
            metadata["annual_salary_min"] = sal_min
        if sal_max is not None:
            metadata["annual_salary_max"] = sal_max
        if sal_min is not None or sal_max is not None:
            metadata["salary_currency"] = "USD"

        query_terms = [
            str(t).strip() for t in (self.config.get("query_terms") or []) if str(t).strip()
        ]
        if query_terms:
            searchable = " ".join(
                [title, description, " ".join(metadata.get("tags", []))]
            ).lower()
            matched = [term for term in query_terms if term.lower() in searchable]
            metadata["query_terms"] = query_terms
            if matched:
                metadata["matched_query_terms"] = matched

        return AdapterItemDTO(
            source_key=source_key,
            source_url=validated_url,
            retrieved_at=datetime.now(timezone.utc),
            title=title,
            description=description,
            location_text=location_text,
            published_at=published_at,
            metadata=metadata,
            raw_payload=dict(raw_item),
        )

    async def fetch_page(
        self,
        cursor: str | None = None,
        since: datetime | None = None,
        limit: int = 25,
    ) -> FetchPageResult:
        if self._closed:
            raise ValidationFailedError("RemoteOKAdapter is closed.")
        await self.validate_config()
        if limit < 1:
            raise ValidationFailedError("Pagination limit must be >= 1.")

        offset = 0
        if cursor is not None and cursor.strip() != "":
            try:
                offset = int(cursor.strip())
            except ValueError as exc:
                raise ValidationFailedError(f"Invalid RemoteOK cursor '{cursor}'.") from exc
            if offset < 0:
                raise ValidationFailedError("RemoteOK cursor must be non-negative.")

        if self._cached_raw_items is None:
            response = await self._get_client().get(self._effective_url())
            self._requests_made += 1
            self._update_rate_limit_headers(response)
            response.raise_for_status()

            payload = response.json()
            if not isinstance(payload, list):
                raise ValidationFailedError("RemoteOK API response must be a JSON array.")

            # RemoteOK returns a leading legal/metadata row without job 'id' and 'position'.
            self._cached_raw_items = [
                row
                for row in payload
                if isinstance(row, dict) and row.get("id") and row.get("position")
            ]

        job_rows = self._cached_raw_items

        if since is not None:
            since_utc = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
            filtered_rows: list[dict[str, Any]] = []
            for row in job_rows:
                pub_dt = _parse_remoteok_datetime(row)
                if pub_dt is None or pub_dt >= since_utc:
                    filtered_rows.append(row)
            job_rows = filtered_rows

        query_terms = [
            str(t).strip().lower()
            for t in (self.config.get("query_terms") or [])
            if str(t).strip()
        ]
        if query_terms:
            job_rows = [
                row
                for row in job_rows
                if any(
                    term
                    in " ".join(
                        [
                            str(row.get("position") or row.get("title") or ""),
                            str(row.get("description") or ""),
                            " ".join(str(tag) for tag in (row.get("tags") or [])),
                        ]
                    ).lower()
                    for term in query_terms
                )
            ]

        slice_items = job_rows[offset : offset + limit]
        normalized: list[AdapterItemDTO] = []
        errors: list[FetchPageError] = []

        for idx, raw_item in enumerate(slice_items):
            item_key = str(raw_item.get("id") or raw_item.get("slug") or f"index-{offset + idx}")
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

        next_offset = offset + len(slice_items)
        has_more = next_offset < len(job_rows)
        next_cursor = str(next_offset) if has_more else None

        return FetchPageResult(
            items=normalized,
            next_cursor=next_cursor,
            has_more=has_more,
            errors=errors,
            rate_limit=await self.get_rate_limit_state(),
        )

    async def get_rate_limit_state(self) -> RateLimitState:
        remaining = (
            self._remaining
            if self._remaining is not None
            else max(0, self._rate_limit_rpm - self._requests_made)
        )
        return RateLimitState(
            requests_per_minute=self._rate_limit_rpm,
            remaining=remaining,
            reset_at=self._reset_at,
            throttled=self._throttled or remaining == 0,
        )

    async def close(self) -> None:
        self._closed = True
        self._cached_raw_items = None
        if self._owned_client is not None:
            await self._owned_client.aclose()
            self._owned_client = None
