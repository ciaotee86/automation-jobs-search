"""Periodic due-source discovery scheduler and normalized ingestion loop for VPS deployment."""

from __future__ import annotations

import asyncio
import os
import signal
import time
from pathlib import Path

from redis.exceptions import RedisError
from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings, get_settings
from backend.core.logging import bind_log_context, clear_log_context, configure_logging, get_logger
from backend.db.models import JobEvidence, RawRecord, Source
from backend.db.models.enums import JobLifecycleStatus, PolicyStatus
from backend.db.session import dispose_engine, get_session_factory, init_engine
from backend.integrations.source_adapters.base import AdapterItemDTO
from backend.integrations.source_adapters.registry import build_adapter_for_source
from backend.modules.discovery.runner import DiscoveryRunner
from backend.modules.discovery.scheduler import SchedulerService
from backend.modules.eligibility.evaluator import EligibilityEvaluator
from backend.modules.normalization.deduplicator import DeduplicationService
from backend.modules.normalization.normalizer import normalize_adapter_item
from backend.modules.queueing.redis_client import RedisClientWrapper
from backend.modules.queueing.worker import enqueue_task

logger = get_logger(__name__)
HEARTBEAT_PATH = Path(os.getenv("SCHEDULER_HEARTBEAT_PATH", "/tmp/scheduler.heartbeat"))
POLL_INTERVAL_SECONDS = max(10, int(os.getenv("SCHEDULER_POLL_SECONDS", "60")))
DISCOVERY_LOCK_KEY = "lock:scheduler:discovery_tick"
INGESTION_LOCK_KEY = "lock:scheduler:ingest_raw_records"


def _touch_heartbeat() -> None:
    try:
        HEARTBEAT_PATH.write_text(str(int(time.time())), encoding="utf-8")
    except OSError:
        pass


def _resolve_redis_url(settings: Settings) -> str:
    if "REDIS_URL" in os.environ:
        return os.environ["REDIS_URL"].strip()
    return (settings.redis_url or "").strip()


async def _acquire_distributed_lock(redis_url: str, key: str, ttl_seconds: int) -> bool:
    wrapper = RedisClientWrapper(redis_url)
    try:
        return await wrapper.set_nx_ex(key, "scheduler", max(10, ttl_seconds))
    except (RedisError, OSError, ValueError) as exc:
        logger.warning(
            "Redis lock unavailable",
            extra={"lock_key": key, "error_type": type(exc).__name__},
        )
        return False
    finally:
        await wrapper.close()


async def _build_adapter_item_from_raw(
    raw_record: RawRecord,
    source: Source | None,
) -> AdapterItemDTO | None:
    payload = raw_record.payload_json if isinstance(raw_record.payload_json, dict) else {}

    if source is not None and source.policy_status == PolicyStatus.APPROVED and source.enabled:
        adapter = None
        try:
            adapter = build_adapter_for_source(source)
            return adapter.normalize(payload)
        except Exception:
            pass
        finally:
            if adapter is not None:
                try:
                    await adapter.close()
                except Exception:
                    pass

    title = str(payload.get("title") or "").strip()
    source_url = str(
        payload.get("source_url") or payload.get("url") or raw_record.source_url or ""
    ).strip()
    if not title or not source_url:
        return None

    source_key = str(
        payload.get("source_key") or payload.get("id") or raw_record.external_id or raw_record.id
    ).strip()
    description = str(payload.get("description") or raw_record.payload_text or "")
    location_raw = (
        payload.get("location_text") if "location_text" in payload else payload.get("location")
    )
    location_text = str(location_raw).strip() if location_raw is not None else None
    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}

    return AdapterItemDTO(
        source_key=source_key,
        source_url=source_url,
        retrieved_at=raw_record.retrieved_at,
        title=title,
        description=description,
        location_text=location_text,
        published_at=payload.get("published_at"),
        metadata=metadata,
        raw_payload=payload,
    )


async def _ingest_pending_raw_records(session: AsyncSession, *, limit: int = 50) -> int:
    """Normalize, deduplicate, and prefilter unlinked RawRecords into canonical Jobs."""
    pending_records = list(
        (
            await session.execute(
                select(RawRecord)
                .where(
                    ~exists(
                        select(JobEvidence.id).where(JobEvidence.raw_record_id == RawRecord.id)
                    )
                )
                .order_by(RawRecord.created_at.asc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    if not pending_records:
        return 0

    ingested = 0
    for raw_record in pending_records:
        try:
            source = await session.get(Source, raw_record.source_id)
            item_dto = await _build_adapter_item_from_raw(raw_record, source)
            if item_dto is None:
                continue

            normalized = normalize_adapter_item(
                item_dto,
                source_id=raw_record.source_id,
                raw_record_id=raw_record.id,
            )
            upsert_result = await DeduplicationService.upsert_or_merge_job(
                session,
                normalized,
                actor_id="scheduler_ingestion",
            )
            if (
                upsert_result.created
                and upsert_result.job.lifecycle_status == JobLifecycleStatus.DISCOVERED
            ):
                await EligibilityEvaluator.evaluate_job(
                    session,
                    upsert_result.job,
                    raw_record_id=raw_record.id,
                    actor_id="scheduler_ingestion",
                )
            await session.commit()
            ingested += 1
        except Exception as exc:
            await session.rollback()
            logger.warning(
                "Normalized ingestion failed for raw record",
                extra={
                    "raw_record_id": str(raw_record.id),
                    "error_type": type(exc).__name__,
                },
            )

    if ingested > 0:
        logger.info("Normalized ingestion batch completed", extra={"ingested_count": ingested})
    return ingested


async def _run_tick() -> None:
    settings = get_settings()
    factory = get_session_factory()
    redis_url = _resolve_redis_url(settings)
    lock_ttl = max(30, POLL_INTERVAL_SECONDS - 5)

    async with factory() as session:
        due_sources = await SchedulerService.select_due_sources(session, settings=settings)
        if due_sources:
            if redis_url:
                if await _acquire_distributed_lock(redis_url, DISCOVERY_LOCK_KEY, lock_ttl):
                    bucket = int(time.time() // POLL_INTERVAL_SECONDS)
                    job_id = await enqueue_task(
                        "run_discovery_tick",
                        idempotency_key=f"scheduler:run_discovery_tick:{bucket}",
                        redis_url=redis_url,
                    )
                    logger.info(
                        "Enqueued run_discovery_tick onto ARQ",
                        extra={"due_sources": len(due_sources), "arq_job_id": job_id},
                    )
                else:
                    logger.debug("Discovery tick skipped: distributed lock already held")
            else:
                runner = DiscoveryRunner(settings=settings)
                for source in due_sources:
                    try:
                        adapter = build_adapter_for_source(source)
                        summary = await runner.run_source(
                            session,
                            source,
                            adapter,
                            actor_id="scheduler",
                        )
                        await session.commit()
                        logger.info(
                            "Scheduled discovery run completed",
                            extra={
                                "source_id": str(source.id),
                                "status": summary.status,
                                "records_seen": summary.records_seen,
                                "records_created": summary.records_created,
                            },
                        )
                    except Exception as exc:
                        await session.rollback()
                        logger.warning(
                            "Scheduled discovery run failed",
                            extra={
                                "source_id": str(source.id),
                                "error_type": type(exc).__name__,
                            },
                        )

        if not redis_url or await _acquire_distributed_lock(redis_url, INGESTION_LOCK_KEY, lock_ttl):
            await _ingest_pending_raw_records(session)

        _touch_heartbeat()


async def main() -> None:
    settings = get_settings()
    configure_logging(level=settings.log_level, service="scheduler")
    tokens = bind_log_context(service="scheduler")
    init_engine(settings.database_url)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    logger.info("Scheduler loop started", extra={"poll_interval_seconds": POLL_INTERVAL_SECONDS})
    _touch_heartbeat()

    try:
        while not stop_event.is_set():
            try:
                await _run_tick()
            except Exception as exc:
                logger.exception("Scheduler tick error", extra={"error_type": type(exc).__name__})
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=POLL_INTERVAL_SECONDS)
            except TimeoutError:
                continue
    finally:
        await dispose_engine()
        logger.info("Scheduler loop stopped")
        clear_log_context(tokens)


if __name__ == "__main__":
    asyncio.run(main())
