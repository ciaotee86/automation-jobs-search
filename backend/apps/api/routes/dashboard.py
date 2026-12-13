"""Dashboard summary, conversion funnel, source health, and worker health endpoints."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.apps.api.deps import get_current_operator, get_db
from backend.apps.api.schemas import (
    ApiResponse,
    DashboardFunnelData,
    DashboardSummaryData,
    OperatorProfile,
    SourceHealthData,
    WorkerHealthData,
    envelope,
)
from backend.core.config import Settings, get_settings
from backend.modules.reporting.service import ReportingService

router = APIRouter(prefix="/dashboard", tags=["Dashboard"])


@router.get("/summary", response_model=ApiResponse[DashboardSummaryData])
async def get_dashboard_summary(
    request: Request,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    range_key: str = Query(default="7d", alias="range", max_length=16),
) -> dict[str, Any]:
    """Return time-bounded overview KPIs with strict Draft vs Sent separation."""
    summary = await ReportingService.get_summary(
        db,
        range_key=range_key,
        settings=settings,
    )
    return envelope(request, summary)


@router.get("/funnel", response_model=ApiResponse[DashboardFunnelData])
async def get_dashboard_funnel(
    request: Request,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    range_key: str = Query(default="7d", alias="range", max_length=16),
) -> dict[str, Any]:
    """Return stage-by-stage conversion funnel metrics with explicit denominators."""
    funnel = await ReportingService.get_funnel(db, range_key=range_key)
    return envelope(request, funnel)


@router.get("/source-health", response_model=ApiResponse[list[SourceHealthData]])
async def get_dashboard_source_health(
    request: Request,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    range_key: str = Query(default="7d", alias="range", max_length=16),
) -> dict[str, Any]:
    """Return per-source yield, noise, failure rate, and schedule health telemetry."""
    items = await ReportingService.get_source_health(db, range_key=range_key)
    return envelope(request, items)


@router.get("/worker-health", response_model=ApiResponse[list[WorkerHealthData]])
async def get_dashboard_worker_health(
    request: Request,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """Return operational worker heartbeat, queue depth, and pause states."""
    items = await ReportingService.get_worker_health(db, settings=settings)
    return envelope(request, items)
