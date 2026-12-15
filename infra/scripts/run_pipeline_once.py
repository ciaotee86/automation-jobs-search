"""One-shot pipeline runner for serverless/GitHub Actions cron execution (no ARQ daemon required)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

# Ensure repository root is importable when invoked as `python infra/scripts/run_pipeline_once.py`
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from redis.exceptions import (  # noqa: E402
    ConnectionError as RedisConnectionError,
    TimeoutError as RedisTimeoutError,
)
from sqlalchemy.exc import (  # noqa: E402
    DisconnectionError,
    InterfaceError,
    OperationalError,
    TimeoutError as SQLAlchemyTimeoutError,
)

from backend.apps.worker.main import (  # noqa: E402
    run_ai_batch_tick,
    run_deep_analysis_tick,
    run_discovery_tick,
    run_dlq_retry_tick,
    run_gmail_reply_sync_tick,
    run_retention_cleanup_tick,
)
from backend.core.config import get_settings  # noqa: E402
from backend.core.logging import (  # noqa: E402
    bind_log_context,
    clear_log_context,
    configure_logging,
    get_logger,
)
from backend.db.session import dispose_engine, get_session_factory, init_engine  # noqa: E402
from backend.integrations.gemini.client import aclose_cached_sdk_clients  # noqa: E402
from backend.modules.queueing.redis_client import RedisClientWrapper  # noqa: E402
from infra.scripts.run_scheduler import _ingest_pending_raw_records  # noqa: E402

logger = get_logger(__name__)

# Infrastructure errors indicate DB/Redis outage or execution timeout and must exit non-zero.
INFRASTRUCTURE_ERRORS: tuple[type[BaseException], ...] = (
    OperationalError,
    InterfaceError,
    DisconnectionError,
    SQLAlchemyTimeoutError,
    RedisConnectionError,
    RedisTimeoutError,
    asyncio.TimeoutError,
)


async def _build_optional_redis_wrapper(redis_url: str) -> RedisClientWrapper | None:
    cleaned = (redis_url or "").strip()
    if not cleaned:
        return None
    wrapper = RedisClientWrapper(cleaned, connect_timeout=3.0, socket_timeout=3.0)
    try:
        if await wrapper.ping():
            return wrapper
        logger.warning("Redis ping returned false; continuing with in-memory fallback")
        await wrapper.close()
        return None
    except Exception as exc:
        logger.warning(
            "Redis unavailable; continuing with in-memory fallback",
            extra={"error_type": type(exc).__name__},
        )
        try:
            await wrapper.close()
        except Exception:
            pass
        return None


async def _run_ingest_stage() -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as session:
        ingested = await _ingest_pending_raw_records(session, limit=100)
        return {"status": "ok", "ingested": ingested}


async def run_once() -> int:
    """Execute one full discovery -> ingestion -> AI -> outreach sync -> maintenance pass."""
    settings = get_settings()
    configure_logging(level=settings.log_level, service="pipeline_once")
    tokens = bind_log_context(service="pipeline_once")

    init_engine(settings.database_url)
    redis_wrapper = await _build_optional_redis_wrapper(settings.redis_url)
    ctx: dict[str, Any] = {
        "settings": settings,
        "redis_wrapper": redis_wrapper,
    }

    stages: list[tuple[str, Any]] = [
        ("discovery", lambda: run_discovery_tick(ctx)),
        ("ingest_raw_records", _run_ingest_stage),
        ("ai_batch", lambda: run_ai_batch_tick(ctx)),
        ("deep_analysis", lambda: run_deep_analysis_tick(ctx)),
        ("gmail_reply_sync", lambda: run_gmail_reply_sync_tick(ctx)),
        ("dlq_retry", lambda: run_dlq_retry_tick(ctx)),
        ("retention_cleanup", lambda: run_retention_cleanup_tick(ctx)),
    ]

    infra_failures = 0
    soft_failures = 0
    try:
        for stage_name, stage_fn in stages:
            try:
                result = await stage_fn()
                logger.info(
                    "Pipeline stage completed",
                    extra={"stage": stage_name, "result": result},
                )
            except INFRASTRUCTURE_ERRORS as exc:
                infra_failures += 1
                logger.exception(
                    "Pipeline stage infrastructure failure",
                    extra={"stage": stage_name, "error_type": type(exc).__name__},
                )
            except Exception as exc:
                soft_failures += 1
                logger.warning(
                    "Pipeline stage soft failure",
                    extra={"stage": stage_name, "error_type": type(exc).__name__},
                )
    finally:
        if redis_wrapper is not None:
            try:
                await redis_wrapper.close()
            except Exception:
                pass
        await aclose_cached_sdk_clients()
        await dispose_engine()
        clear_log_context(tokens)

    if soft_failures > 0:
        logger.warning(
            "Pipeline completed with soft stage failures",
            extra={"soft_failures": soft_failures, "infra_failures": infra_failures},
        )

    return 1 if infra_failures > 0 else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_once()))
