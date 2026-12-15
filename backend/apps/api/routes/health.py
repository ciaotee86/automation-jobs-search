"""Liveness and readiness endpoints for operational health checks."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.apps.api.deps import get_current_operator, get_db, get_token_revocation_store
from backend.apps.api.schemas import (
    ApiResponse,
    DependencyCheck,
    HealthLiveData,
    HealthMetricsData,
    HealthReadyData,
    OperatorProfile,
    envelope,
)
from backend.core.config import Settings, get_settings
from backend.core.logging import get_logger
from backend.core.security import verify_access_token
from backend.db.models import DlqItem, Job, Source
from backend.db.models.enums import SourceHealthStatus
from backend.db.session import get_engine, init_engine
from backend.modules.queueing.redis_client import RedisClientWrapper
from backend.modules.queueing.worker import WORKER_HEARTBEAT_KEY

router = APIRouter(prefix="/health", tags=["Health"])
logger = get_logger(__name__)


@router.get("/live", response_model=ApiResponse[HealthLiveData])
async def health_live(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    """Return process liveness status without external dependency calls."""
    payload = HealthLiveData(
        status="live",
        service=settings.service_name,
        timestamp=datetime.now(timezone.utc),
    )
    return envelope(request, payload.model_dump(mode="json"))


async def _check_postgres(settings: Settings) -> DependencyCheck:
    try:
        try:
            engine = get_engine()
        except Exception:
            engine = init_engine(settings.database_url)

        async def _ping_db() -> None:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))

        await asyncio.wait_for(_ping_db(), timeout=2.0)
        return DependencyCheck(status="ok")
    except Exception as exc:
        logger.warning("Readiness DB check failed", extra={"error_type": type(exc).__name__})
        return DependencyCheck(status="failed", detail="PostgreSQL connectivity check failed.")


async def _check_redis_and_worker(settings: Settings) -> tuple[DependencyCheck, DependencyCheck]:
    wrapper = RedisClientWrapper(settings.redis_url, connect_timeout=1.5, socket_timeout=1.5)
    try:
        is_up = await wrapper.ping()
        if not is_up:
            return (
                DependencyCheck(status="failed", detail="Redis ping failed."),
                DependencyCheck(status="stale_or_absent", detail="Redis unavailable."),
            )
        heartbeat = await wrapper.get(WORKER_HEARTBEAT_KEY)
        worker_check = (
            DependencyCheck(status="ok", detail=f"last_heartbeat={heartbeat}")
            if heartbeat
            else DependencyCheck(status="stale_or_absent", detail="No active worker heartbeat yet.")
        )
        return DependencyCheck(status="ok"), worker_check
    except Exception as exc:
        logger.warning("Readiness Redis check failed", extra={"error_type": type(exc).__name__})
        return (
            DependencyCheck(status="failed", detail="Redis connectivity check failed."),
            DependencyCheck(status="stale_or_absent", detail="Redis unavailable."),
        )
    finally:
        await wrapper.close()


async def _is_authenticated_request(request: Request, settings: Settings) -> bool:
    auth_header = request.headers.get("Authorization") or ""
    if not auth_header.lower().startswith("bearer "):
        return False
    token = auth_header[7:].strip()
    if not token:
        return False
    try:
        payload = verify_access_token(
            token,
            secret_key=settings.auth_secret_key,
            algorithms=[settings.auth_algorithm],
        )
        store = get_token_revocation_store(request)
        if await store.is_revoked(
            str(payload.get("jti")) if payload.get("jti") is not None else None,
            redis_url=settings.redis_url,
        ):
            return False
        return True
    except Exception:
        return False


@router.get("/ready", response_model=ApiResponse[HealthReadyData])
async def health_ready(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
):
    """Verify PostgreSQL and Redis connectivity and report worker heartbeat state."""
    is_auth, (db_check, (redis_check, worker_check)) = await asyncio.gather(
        _is_authenticated_request(request, settings),
        asyncio.gather(
            _check_postgres(settings),
            _check_redis_and_worker(settings),
        ),
    )
    all_core_ready = db_check.status == "ok" and redis_check.status == "ok"
    request_id = str(getattr(request.state, "request_id", "") or "")

    # In staging/production, unauthenticated /health/ready exposes minimal status only
    if settings.app_env != "local" and not is_auth:
        if not all_core_ready:
            return JSONResponse(
                status_code=503,
                content={
                    "error": {
                        "code": "SERVICE_UNAVAILABLE",
                        "message": "Infrastructure readiness check failed.",
                        "details": {
                            "status": "not_ready",
                            "database": db_check.status,
                            "redis": redis_check.status,
                        },
                    },
                    "meta": {"request_id": request_id},
                },
            )
        return envelope(
            request,
            {
                "status": "ready",
                "database": db_check.status,
                "redis": redis_check.status,
            },
        )

    if not is_auth:
        checks = {
            "postgresql": DependencyCheck(status=db_check.status),
            "redis": DependencyCheck(status=redis_check.status),
            "worker": DependencyCheck(status=worker_check.status),
        }
    else:
        checks = {
            "postgresql": db_check,
            "redis": redis_check,
            "worker": worker_check,
        }

    if not all_core_ready:
        return JSONResponse(
            status_code=503,
            content={
                "error": {
                    "code": "SERVICE_UNAVAILABLE",
                    "message": "Infrastructure readiness check failed.",
                    "details": {
                        "checks": {k: v.model_dump(exclude_none=True) for k, v in checks.items()},
                    },
                },
                "meta": {"request_id": request_id},
            },
        )

    payload = HealthReadyData(
        status="ready",
        checks=checks,
        outreach_mode=settings.outreach_mode,
        outreach_global_pause=settings.outreach_global_pause,
        timestamp=datetime.now(timezone.utc),
    )
    return envelope(request, payload.model_dump(mode="json"))


async def _get_worker_heartbeat_age_seconds(settings: Settings) -> float | None:
    wrapper = RedisClientWrapper(settings.redis_url, connect_timeout=0.5, socket_timeout=0.5)
    try:
        raw_hb = await asyncio.wait_for(wrapper.get(WORKER_HEARTBEAT_KEY), timeout=0.6)
        if not raw_hb:
            return None
        cleaned = str(raw_hb).strip()
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1] + "+00:00"
        parsed_dt = datetime.fromisoformat(cleaned)
        if parsed_dt.tzinfo is None:
            parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - parsed_dt.astimezone(timezone.utc)).total_seconds()
        return round(max(0.0, age), 3)
    except Exception:
        return None
    finally:
        try:
            await wrapper.close()
        except Exception:
            pass


@router.get("/metrics", response_model=ApiResponse[HealthMetricsData])
async def health_metrics(
    request: Request,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """Return authenticated operational metrics across jobs, DLQ, sources, and worker heartbeat."""
    dlq_pending_count = int(
        (
            await db.execute(
                select(func.count()).select_from(DlqItem).where(DlqItem.status == "PENDING")
            )
        ).scalar_one()
        or 0
    )

    lifecycle_rows = (
        await db.execute(
            select(Job.lifecycle_status, func.count()).group_by(Job.lifecycle_status)
        )
    ).all()
    jobs_by_lifecycle: dict[str, int] = {}
    for status_val, count_val in lifecycle_rows:
        key = status_val.value if hasattr(status_val, "value") else str(status_val)
        jobs_by_lifecycle[key] = int(count_val or 0)

    failed_sources_count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(Source)
                .where(Source.health_status == SourceHealthStatus.FAILED)
            )
        ).scalar_one()
        or 0
    )

    consecutive_col = getattr(Source, "consecutive_failures", None)
    if consecutive_col is not None:
        auto_disabled_filter = and_(
            Source.enabled.is_(False),
            or_(
                Source.health_status == SourceHealthStatus.FAILED,
                consecutive_col >= 5,
            ),
        )
    else:
        auto_disabled_filter = and_(
            Source.enabled.is_(False),
            Source.health_status == SourceHealthStatus.FAILED,
        )

    auto_disabled_sources_count = int(
        (
            await db.execute(
                select(func.count()).select_from(Source).where(auto_disabled_filter)
            )
        ).scalar_one()
        or 0
    )

    worker_heartbeat_age_seconds = await _get_worker_heartbeat_age_seconds(settings)

    payload = HealthMetricsData(
        dlq_pending_count=dlq_pending_count,
        jobs_by_lifecycle=jobs_by_lifecycle,
        failed_sources_count=failed_sources_count,
        auto_disabled_sources_count=auto_disabled_sources_count,
        worker_heartbeat_age_seconds=worker_heartbeat_age_seconds,
    )
    return envelope(request, payload.model_dump(mode="json"))
