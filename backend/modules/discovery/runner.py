"""Discovery execution runner enforcing policy gates, rate limits, raw capture, and SourceRun telemetry."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import httpx
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings, get_settings
from backend.core.errors import (
    AppError,
    ConflictError,
    PolicyViolationError,
    RateLimitError,
    ValidationFailedError,
)
from backend.core.logging import get_logger, redact_string
from backend.db.base import utc_now
from backend.db.models import Job, Source, SourceRun
from backend.db.models.enums import JobLifecycleStatus, SourceHealthStatus
from backend.integrations.source_adapters.base import SourceAdapter
from backend.integrations.source_adapters.mock_fixture import MockFixtureAdapter
from backend.integrations.source_adapters.ssrf import (
    SSRFBlockedError,
    validate_outbound_url,
    validate_outbound_url_strict,
)
from backend.modules.audit.service import record_audit_event
from backend.modules.discovery.pipeline import IngestionPipeline
from backend.modules.discovery.rate_limiter import SourceRateLimiter
from backend.modules.discovery.raw_store import RawStore
from backend.modules.discovery.scheduler import (
    AdaptiveScheduleCalculator,
    SchedulerService,
    SourceSignalMetrics,
)
from backend.modules.sources.policy import assert_source_scannable

logger = get_logger(__name__)

_TRANSIENT_ERROR_CODES = frozenset(
    {
        "RATE_LIMITED",
        "TIMEOUT",
        "TIMEOUT_ERROR",
        "READ_TIMEOUT",
        "CONNECT_TIMEOUT",
        "HTTP_429",
        "HTTP_500",
        "HTTP_502",
        "HTTP_503",
        "HTTP_504",
        "SERVICE_UNAVAILABLE",
    }
)
_PERMANENT_ERROR_CODES = frozenset(
    {
        "POLICY_VIOLATION",
        "VALIDATION_ERROR",
        "SSRF_BLOCKED",
        "CURSOR_LOOP",
        "HTTP_401",
        "HTTP_403",
        "HTTP_404",
        "UNAUTHORIZED",
        "FORBIDDEN",
        "NOT_FOUND",
    }
)


_QUALIFIED_JOB_STATUSES = frozenset(
    {
        JobLifecycleStatus.QUALIFIED,
        JobLifecycleStatus.DEEP_ANALYSIS_PENDING,
        JobLifecycleStatus.DEEP_ANALYZED,
        JobLifecycleStatus.CONTACT_PENDING,
        JobLifecycleStatus.CONTACT_READY,
    }
)


def _is_permanent_source_error(err: dict[str, Any]) -> bool:
    """Classify whether a discovery error represents a permanent source-level failure."""
    if err.get("item_key") is not None:
        return False

    http_status = err.get("http_status")
    if http_status in {401, 403, 404}:
        return True
    if http_status == 429 or (isinstance(http_status, int) and 500 <= http_status < 600):
        return False

    code = str(err.get("error_code") or "").strip().upper()
    if code in _PERMANENT_ERROR_CODES:
        return True
    if code in _TRANSIENT_ERROR_CODES or "TIMEOUT" in code or code.startswith("HTTP_5"):
        return False

    return err.get("retryable") is False


class DiscoveryRunSummary(BaseModel):
    """Structured result of executing a single source discovery run."""

    source_id: uuid.UUID
    source_run_id: uuid.UUID
    status: str
    records_seen: int = 0
    records_created: int = 0
    records_updated: int = 0
    pages_fetched: int = 0
    errors: list[dict[str, Any]] = Field(default_factory=list)
    raw_record_ids: list[uuid.UUID] = Field(default_factory=list)


class DiscoveryRunner:
    """Runs an approved source's adapter safely and records SourceRun + RawRecords."""

    def __init__(
        self,
        *,
        rate_limiter: SourceRateLimiter | None = None,
        raw_store: RawStore | None = None,
        settings: Settings | None = None,
        redis_wrapper: Any | None = None,
    ) -> None:
        self._settings = settings
        self._rate_limiter = rate_limiter or SourceRateLimiter(redis_wrapper=redis_wrapper)
        self._raw_store = raw_store or RawStore(settings=settings)
        self._redis_wrapper = redis_wrapper

    async def run_source(
        self,
        session: AsyncSession,
        source: Source,
        adapter: SourceAdapter,
        *,
        since: Any | None = None,
        page_limit: int = 25,
        max_pages: int = 10,
        discovery_paused: bool | None = None,
        actor_id: str = "scheduler",
        correlation_id: str | None = None,
        close_adapter: bool = True,
    ) -> DiscoveryRunSummary:
        """Execute paginated discovery for an APPROVED, enabled source."""
        cfg = self._settings or get_settings()
        paused = (
            discovery_paused
            if discovery_paused is not None
            else await SchedulerService.is_discovery_paused(session, settings=cfg)
        )
        assert_source_scannable(source, discovery_paused=paused)

        async with SchedulerService.source_scan_lock(
            source.id,
            redis_wrapper=self._redis_wrapper,
        ):
            return await self._execute_locked_run(
                session,
                source,
                adapter,
                cfg=cfg,
                since=since,
                page_limit=page_limit,
                max_pages=max_pages,
                actor_id=actor_id,
                correlation_id=correlation_id,
                close_adapter=close_adapter,
            )

    async def _execute_locked_run(
        self,
        session: AsyncSession,
        source: Source,
        adapter: SourceAdapter,
        *,
        cfg: Settings,
        since: Any | None = None,
        page_limit: int = 25,
        max_pages: int = 10,
        actor_id: str = "scheduler",
        correlation_id: str | None = None,
        close_adapter: bool = True,
    ) -> DiscoveryRunSummary:
        started_at = utc_now()
        run = SourceRun(
            source_id=source.id,
            started_at=started_at,
            status="RUNNING",
            records_seen=0,
            records_created=0,
            records_updated=0,
            request_metadata_json={},
        )
        session.add(run)
        source.last_attempt_at = started_at
        await session.flush()

        records_seen = 0
        records_created = 0
        records_updated = 0
        pages_fetched = 0
        errors: list[dict[str, Any]] = []
        raw_record_ids: list[uuid.UUID] = []

        effective_rpm = int(source.rate_limit_rpm or cfg.source_default_rate_limit_rpm)
        retention_days = int(
            (source.config_json or {}).get("retention_days") or cfg.raw_retention_days
        )
        url_validator = (
            validate_outbound_url
            if isinstance(adapter, MockFixtureAdapter)
            else validate_outbound_url_strict
        )

        try:
            url_validator(source.base_url)
            await adapter.validate_config()

            cursor: str | None = None
            seen_cursors: set[str] = set()

            while pages_fetched < max(1, max_pages):
                rl_decision = await self._rate_limiter.check_and_consume(
                    source.id,
                    rpm_limit=effective_rpm,
                )
                if not rl_decision.allowed:
                    errors.append(
                        {
                            "error_code": "RATE_LIMITED",
                            "message": f"Per-source rate limit ({rl_decision.limit} rpm) reached.",
                            "reset_after_seconds": rl_decision.reset_after_seconds,
                            "retryable": True,
                        }
                    )
                    break

                page = await adapter.fetch_page(cursor=cursor, since=since, limit=page_limit)
                pages_fetched += 1

                for page_err in page.errors:
                    err_dict = page_err.model_dump(mode="json")
                    if isinstance(err_dict.get("message"), str):
                        err_dict["message"] = redact_string(
                            err_dict["message"],
                            extra_secrets=cfg.iter_secret_values(),
                        )
                    errors.append(err_dict)

                for item in page.items:
                    records_seen += 1
                    try:
                        safe_item_url = url_validator(item.source_url)
                        capture = await self._raw_store.persist_raw_record(
                            session,
                            source_id=source.id,
                            source_run_id=run.id,
                            external_id=item.source_key,
                            source_url=safe_item_url,
                            retrieved_at=item.retrieved_at,
                            payload_json=item.raw_payload or item.model_dump(mode="json"),
                            payload_text=item.description,
                            retention_days=retention_days,
                        )
                        raw_record_ids.append(capture.record.id)
                        if capture.created:
                            records_created += 1
                        else:
                            records_updated += 1

                        ingest_res = await IngestionPipeline.ingest_adapter_item(
                            session,
                            source=source,
                            raw_record=capture.record,
                            item=item,
                            actor_id=actor_id,
                            correlation_id=correlation_id,
                        )
                        if capture.record in session:
                            session.expunge(capture.record)
                        if ingest_res.job in session:
                            session.expunge(ingest_res.job)
                    except Exception as item_exc:
                        err_code = item_exc.code if isinstance(item_exc, AppError) else type(item_exc).__name__
                        safe_msg = redact_string(
                            str(item_exc),
                            extra_secrets=cfg.iter_secret_values(),
                        )
                        errors.append(
                            {
                                "item_key": item.source_key,
                                "error_code": err_code,
                                "message": safe_msg,
                                "retryable": False,
                            }
                        )

                if not page.has_more or not page.next_cursor:
                    break
                if page.next_cursor in seen_cursors or page.next_cursor == cursor:
                    errors.append(
                        {
                            "error_code": "CURSOR_LOOP",
                            "message": "Adapter returned repeating pagination cursor; stopping.",
                            "retryable": False,
                        }
                    )
                    break
                seen_cursors.add(page.next_cursor)
                cursor = page.next_cursor

        except ConflictError:
            raise
        except Exception as exc:
            err_code = exc.code if isinstance(exc, AppError) else type(exc).__name__
            http_status: int | None = None
            if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
                http_status = int(exc.response.status_code)
                err_code = f"HTTP_{http_status}"

            is_transient = (
                isinstance(
                    exc,
                    (
                        RateLimitError,
                        httpx.TimeoutException,
                        TimeoutError,
                        httpx.TransportError,
                    ),
                )
                or (http_status is not None and (http_status == 429 or http_status >= 500))
            )
            is_permanent = (
                isinstance(
                    exc,
                    (PolicyViolationError, ValidationFailedError, SSRFBlockedError),
                )
                or (http_status in {401, 403, 404})
                or (isinstance(exc, AppError) and not is_transient)
            )
            retryable = is_transient and not is_permanent
            safe_exc_msg = redact_string(str(exc), extra_secrets=cfg.iter_secret_values())
            logger.warning(
                "Source discovery run encountered error",
                extra={"source_id": str(source.id), "error_code": err_code},
            )
            err_entry: dict[str, Any] = {
                "error_code": err_code,
                "message": safe_exc_msg,
                "retryable": retryable,
            }
            if http_status is not None:
                err_entry["http_status"] = http_status
            errors.append(err_entry)
        finally:
            if close_adapter:
                try:
                    await adapter.close()
                except Exception as close_exc:
                    logger.warning(
                        "Failed to close source adapter cleanly",
                        extra={"source_id": str(source.id), "error_type": type(close_exc).__name__},
                    )

        finished_at = utc_now()
        has_permanent_error = any(_is_permanent_source_error(err) for err in errors)
        auto_disabled = False
        was_enabled = bool(source.enabled)
        if has_permanent_error or (
            errors and records_seen == 0 and records_created == 0 and records_updated == 0
        ):
            final_status = "FAILED"
            source.health_status = SourceHealthStatus.FAILED
            source.consecutive_failures = int(source.consecutive_failures or 0) + 1
            if source.consecutive_failures >= 5:
                source.enabled = False
                auto_disabled = True
        elif errors:
            final_status = "PARTIAL_SUCCESS"
            source.health_status = SourceHealthStatus.DEGRADED
            source.last_success_at = finished_at
        else:
            final_status = "SUCCESS"
            source.health_status = SourceHealthStatus.HEALTHY
            source.consecutive_failures = 0
            source.last_success_at = finished_at

        run.finished_at = finished_at
        run.status = final_status
        run.records_seen = records_seen
        run.records_created = records_created
        run.records_updated = records_updated
        if errors:
            run.error_code = str(errors[0].get("error_code") or "PARTIAL_ERROR")[:64]
            run.error_summary = redact_string(
                "; ".join(str(e.get("message") or "") for e in errors[:5]),
                extra_secrets=cfg.iter_secret_values(),
            )[:2000]
        run.request_metadata_json = {
            "pages_fetched": pages_fetched,
            "errors": errors,
        }

        await session.flush()

        job_rows = (
            await session.execute(
                select(Job.lifecycle_status, func.count())
                .where(Job.primary_source_id == source.id)
                .group_by(Job.lifecycle_status)
            )
        ).all()
        qualified_count = 0
        noise_count = 0
        total_jobs = 0
        for lc_status, cnt in job_rows:
            c = int(cnt or 0)
            total_jobs += c
            if lc_status in _QUALIFIED_JOB_STATUSES:
                qualified_count += c
            elif lc_status == JobLifecycleStatus.REJECTED:
                noise_count += c

        recent_statuses = (
            await session.execute(
                select(SourceRun.status)
                .where(SourceRun.source_id == source.id)
                .order_by(SourceRun.started_at.desc())
                .limit(10)
            )
        ).scalars().all()
        total_runs = len(recent_statuses)
        error_count = sum(1 for st in recent_statuses if st in {"FAILED", "PARTIAL_SUCCESS"})

        metrics = SourceSignalMetrics(
            records_seen=max(total_jobs, records_seen),
            qualified_count=qualified_count,
            noise_count=noise_count,
            error_count=error_count,
            total_runs=max(1, total_runs),
        )
        await AdaptiveScheduleCalculator().apply_to_source(
            session,
            source,
            metrics,
            actor_id=actor_id,
            correlation_id=correlation_id,
        )

        source.next_scan_at = finished_at + timedelta(seconds=int(source.scan_interval_seconds))
        await session.flush()

        await record_audit_event(
            session,
            actor_type="SYSTEM",
            actor_id=actor_id,
            action="SOURCE_RUN_COMPLETED",
            entity_type="source_run",
            entity_id=str(run.id),
            before_json=None,
            after_json={
                "source_id": str(source.id),
                "status": final_status,
                "records_seen": records_seen,
                "records_created": records_created,
                "records_updated": records_updated,
                "error_count": len(errors),
            },
            reason=f"Source run finished with status {final_status}",
            correlation_id=correlation_id,
        )

        if auto_disabled:
            await record_audit_event(
                session,
                actor_type="SYSTEM",
                actor_id=actor_id,
                action="SOURCE_AUTO_DISABLED",
                entity_type="source",
                entity_id=str(source.id),
                before_json={"enabled": was_enabled},
                after_json={
                    "enabled": False,
                    "consecutive_failures": source.consecutive_failures,
                },
                reason=(
                    f"Source automatically disabled after {source.consecutive_failures} consecutive failures."
                ),
                correlation_id=correlation_id,
            )

        return DiscoveryRunSummary(
            source_id=source.id,
            source_run_id=run.id,
            status=final_status,
            records_seen=records_seen,
            records_created=records_created,
            records_updated=records_updated,
            pages_fetched=pages_fetched,
            errors=errors,
            raw_record_ids=raw_record_ids,
        )
