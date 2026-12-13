"""Liveness and readiness endpoints for operational health checks."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from backend.apps.api.deps import get_token_revocation_store
from backend.apps.api.schemas import (
    ApiResponse,
    DependencyCheck,
    HealthLiveData,
    HealthReadyData,
    envelope,
)
from backend.core.config import Settings, get_settings
from backend.core.logging import get_logger
from backend.core.security import verify_access_token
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
