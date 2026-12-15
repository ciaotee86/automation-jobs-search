"""arq worker configuration scaffold and enqueue helpers."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings

from backend.core.config import Settings, get_settings
from backend.core.logging import bind_log_context, clear_log_context, configure_logging, get_logger
from backend.db.session import init_engine
from backend.integrations.gemini.client import aclose_cached_sdk_clients
from backend.modules.queueing.idempotency import build_idempotency_key
from backend.modules.queueing.redis_client import RedisClientWrapper

logger = get_logger(__name__)

WORKER_HEARTBEAT_KEY = "worker:heartbeat"
WORKER_HEARTBEAT_TTL_SECONDS = 120


def parse_redis_settings(redis_url: str | None = None) -> RedisSettings:
    """Parse a Redis URL into arq RedisSettings."""
    url = redis_url or get_settings().redis_url
    parsed = urlparse(url)
    host = parsed.hostname or "localhost"
    port = parsed.port or 6379
    database = 0
    if parsed.path and parsed.path != "/":
        try:
            database = int(parsed.path.lstrip("/"))
        except ValueError:
            database = 0
    return RedisSettings(
        host=host,
        port=port,
        password=parsed.password,
        username=parsed.username,
        database=database,
        ssl=(parsed.scheme == "rediss"),
    )


async def worker_heartbeat(ctx: dict[str, Any]) -> dict[str, str]:
    """Periodic worker heartbeat stored in Redis for readiness and worker-health visibility."""
    now_iso = datetime.now(timezone.utc).isoformat()
    redis_wrapper: RedisClientWrapper | None = ctx.get("redis_wrapper")
    if redis_wrapper is not None:
        await redis_wrapper.set(WORKER_HEARTBEAT_KEY, now_iso, ex=WORKER_HEARTBEAT_TTL_SECONDS)
    elif "redis" in ctx and ctx["redis"] is not None:
        await ctx["redis"].set(WORKER_HEARTBEAT_KEY, now_iso, ex=WORKER_HEARTBEAT_TTL_SECONDS)
    return {"status": "ok", "timestamp": now_iso}


async def startup(ctx: dict[str, Any]) -> None:
    """Initialize logging, DB engine, and Redis wrapper on worker startup."""
    settings: Settings = get_settings()
    configure_logging(level=settings.log_level, service="worker")
    tokens = bind_log_context(service="worker")
    ctx["log_tokens"] = tokens
    ctx["settings"] = settings
    ctx["engine"] = init_engine(settings.database_url)
    ctx["redis_wrapper"] = RedisClientWrapper(settings.redis_url)
    await worker_heartbeat(ctx)
    logger.info("ARQ worker started", extra={"queue_concurrency": settings.queue_concurrency})


async def shutdown(ctx: dict[str, Any]) -> None:
    """Cleanly dispose worker resources on shutdown."""
    redis_wrapper: RedisClientWrapper | None = ctx.get("redis_wrapper")
    if redis_wrapper is not None:
        await redis_wrapper.close()
    await aclose_cached_sdk_clients()
    engine = ctx.get("engine")
    if engine is not None and hasattr(engine, "dispose"):
        await engine.dispose()
    logger.info("ARQ worker stopped")
    clear_log_context(ctx.get("log_tokens"))


async def enqueue_task(
    function_name: str,
    *args: Any,
    idempotency_key: str | None = None,
    defer_by_seconds: int | None = None,
    redis_url: str | None = None,
    **kwargs: Any,
) -> str | None:
    """Enqueue an async task onto arq Redis pool with an optional idempotency job_id."""
    pool: ArqRedis = await create_pool(parse_redis_settings(redis_url))
    try:
        job_id = idempotency_key or build_idempotency_key(function_name, *args)
        job = await pool.enqueue_job(
            function_name,
            *args,
            _job_id=job_id,
            _defer_by=defer_by_seconds,
            **kwargs,
        )
        return job.job_id if job is not None else job_id
    finally:
        await pool.aclose()


class WorkerSettings:
    """Base arq WorkerSettings scaffold extended by apps/worker/main.py in later phases."""

    redis_settings = parse_redis_settings()
    functions = [worker_heartbeat]
    cron_jobs: list[Any] = []
    on_startup = startup
    on_shutdown = shutdown
    max_jobs = get_settings().queue_concurrency
    job_timeout = 300
    max_tries = 3
    retry_jobs = True
