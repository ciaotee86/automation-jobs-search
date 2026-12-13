"""Discovery execution runner enforcing policy gates, rate limits, raw capture, and SourceRun telemetry."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings, get_settings
from backend.core.errors import AppError, ConflictError
from backend.core.logging import get_logger, redact_string
from backend.db.base import utc_now
from backend.db.models import Source, SourceRun
from backend.db.models.enums import SourceHealthStatus
from backend.integrations.source_adapters.base import SourceAdapter
from backend.integrations.source_adapters.mock_fixture import MockFixtureAdapter
from backend.integrations.source_adapters.ssrf import (
    validate_outbound_url,
    validate_outbound_url_strict,
)
from backend.modules.audit.service import record_audit_event
from backend.modules.discovery.pipeline import IngestionPipeline
from backend.modules.discovery.rate_limiter import SourceRateLimiter
from backend.modules.discovery.raw_store import RawStore
from backend.modules.discovery.scheduler import SchedulerService
from backend.modules.sources.policy import assert_source_scannable

logger = get_logger(__name__)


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

                        await IngestionPipeline.ingest_adapter_item(
                            session,
                            source=source,
                            raw_record=capture.record,
                            item=item,
                            actor_id=actor_id,
                            correlation_id=correlation_id,
                        )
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
            safe_exc_msg = redact_string(str(exc), extra_secrets=cfg.iter_secret_values())
            logger.warning(
                "Source discovery run encountered error",
                extra={"source_id": str(source.id), "error_code": err_code},
            )
            errors.append(
                {
                    "error_code": err_code,
                    "message": safe_exc_msg,
                    "retryable": not isinstance(exc, AppError),
                }
            )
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
        if errors and (records_seen > 0 or records_created > 0 or records_updated > 0):
            final_status = "PARTIAL_SUCCESS"
            source.health_status = SourceHealthStatus.DEGRADED
            source.last_success_at = finished_at
        elif errors:
            final_status = "FAILED"
            source.health_status = SourceHealthStatus.FAILED
        else:
            final_status = "SUCCESS"
            source.health_status = SourceHealthStatus.HEALTHY
            source.last_success_at = finished_at

        source.next_scan_at = finished_at + timedelta(seconds=int(source.scan_interval_seconds))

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
