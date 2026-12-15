"""Source Registry CRUD, compliance policy transitions, manual scan, and run history endpoints."""

from __future__ import annotations

import re
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request, status
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from backend.apps.api.deps import get_current_operator, get_db, get_request_id
from backend.apps.api.schemas import ApiResponse, OperatorProfile, envelope
from backend.core.config import Settings, get_settings
from backend.core.errors import ConflictError, PolicyViolationError, ValidationFailedError
from backend.db.models import SourceRun
from backend.db.models.enums import AccessMethod, PolicyStatus, SourceType
from backend.integrations.source_adapters.authorized_alert import (
    AuthorizedAlertAdapter,
    parse_alert_email_payload,
)
from backend.integrations.source_adapters.registry import build_adapter_for_source
from backend.integrations.source_adapters.ssrf import SSRFBlockedError
from backend.modules.audit.service import record_audit_event
from backend.modules.discovery.runner import DiscoveryRunner
from backend.modules.discovery.scheduler import SchedulerService
from backend.modules.queueing.idempotency import IdempotencyHelper, build_idempotency_key
from backend.modules.sources.policy import (
    approve_source,
    assert_source_scannable,
    block_source,
    is_platform_messaging_only_source,
    is_upwork_source,
    mark_review_due,
    pause_source,
    serialize_source,
)
from backend.modules.sources.schemas import (
    SourceActionRequest,
    SourceApproveRequest,
    SourceCreateRequest,
    SourceData,
    SourceReasonRequest,
    SourceRunData,
    SourceScanRequest,
    SourceUpdateRequest,
)
from backend.modules.sources.service import SourceService

router = APIRouter(prefix="/sources", tags=["Sources"])

_idempotency = IdempotencyHelper()
_IDEMPOTENCY_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


_MAX_ALERT_PAYLOAD_CHARS = 200_000
_MAX_ALERT_ITEMS = 100


def _validate_alert_field_bounds(value: Any, *, field_name: str) -> bool:
    """Validate alert payload size limits and return True when non-empty content is present."""
    if value is None:
        return False
    if isinstance(value, str):
        if len(value) > _MAX_ALERT_PAYLOAD_CHARS:
            raise ValueError(
                f"{field_name} exceeds maximum length of {_MAX_ALERT_PAYLOAD_CHARS} characters."
            )
        return bool(value.strip())
    if isinstance(value, list):
        if len(value) > _MAX_ALERT_ITEMS:
            raise ValueError(
                f"{field_name} exceeds maximum length of {_MAX_ALERT_ITEMS} items."
            )
        return len(value) > 0
    if isinstance(value, dict):
        if not value:
            return False
        for nested_key in ("items", "alert_items"):
            nested = value.get(nested_key)
            if isinstance(nested, list):
                if len(nested) > _MAX_ALERT_ITEMS:
                    raise ValueError(
                        f"{field_name}.{nested_key} exceeds maximum length of {_MAX_ALERT_ITEMS} items."
                    )
                return len(nested) > 0
        return True
    return False


class SourceAlertImportRequest(BaseModel):
    """Operator-submitted authorized saved-search/email alert payload (text, HTML, RFC-822, or JSON)."""

    payload: str | dict[str, Any] | list[Any] | None = None
    raw_alert_payload: str | dict[str, Any] | list[Any] | None = None
    content: str | None = None
    items: list[dict[str, Any]] | None = None
    alert_name: str | None = Field(default=None, max_length=255)
    reason: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _require_alert_content(self) -> SourceAlertImportRequest:
        has_payload = _validate_alert_field_bounds(self.payload, field_name="payload")
        has_raw = _validate_alert_field_bounds(
            self.raw_alert_payload, field_name="raw_alert_payload"
        )
        has_content = _validate_alert_field_bounds(self.content, field_name="content")
        has_items = _validate_alert_field_bounds(self.items, field_name="items")
        if not (has_payload or has_raw or has_content or has_items):
            raise ValueError(
                "One of payload, raw_alert_payload, content, or items must be provided and non-empty."
            )
        return self


def _serialize_run(run: SourceRun) -> dict[str, Any]:
    return SourceRunData(
        id=run.id,
        source_id=run.source_id,
        started_at=run.started_at,
        finished_at=run.finished_at,
        status=run.status,
        records_seen=int(run.records_seen or 0),
        records_created=int(run.records_created or 0),
        records_updated=int(run.records_updated or 0),
        error_code=run.error_code,
        error_summary=run.error_summary,
        request_metadata_json=dict(run.request_metadata_json or {}),
        created_at=run.created_at,
    ).model_dump(mode="json")


@router.get("", response_model=ApiResponse[list[SourceData]])
async def list_sources(
    request: Request,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    policy_status: PolicyStatus | None = Query(default=None),
    enabled: bool | None = Query(default=None),
    source_type: SourceType | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> dict[str, Any]:
    """List registered sources with server-side filtering and pagination."""
    offset = (page - 1) * page_size
    rows, total = await SourceService.list_sources(
        db,
        policy_status=policy_status,
        enabled=enabled,
        source_type=source_type,
        limit=page_size,
        offset=offset,
    )
    metrics_map = await SourceService.get_source_metrics_map(db, [row.id for row in rows])
    return envelope(
        request,
        [serialize_source(row, **metrics_map.get(row.id, {})) for row in rows],
        page=page,
        page_size=page_size,
        total=total,
    )


@router.post("", status_code=status.HTTP_201_CREATED, response_model=ApiResponse[SourceData])
async def create_source(
    request: Request,
    body: SourceCreateRequest,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Create a source configuration starting in PENDING_REVIEW (or BLOCKED for Upwork) with enabled=false."""
    source = await SourceService.create_source(
        db,
        name=body.name,
        source_type=body.source_type,
        base_url=body.base_url,
        access_method=body.access_method,
        scan_interval_seconds=body.scan_interval_seconds,
        rate_limit_rpm=body.rate_limit_rpm,
        policy_evidence_url=body.policy_evidence_url,
        source_fit_status=body.source_fit_status,
        target_markets=body.target_markets,
        languages=body.languages,
        project_types_supported=body.project_types_supported,
        config_json=body.config_json,
        actor_id=operator.username,
        reason=body.reason,
        correlation_id=get_request_id(request),
    )
    await db.commit()
    await db.refresh(source)
    return envelope(request, serialize_source(source))


@router.get("/{source_id}", response_model=ApiResponse[SourceData])
async def get_source(
    request: Request,
    source_id: uuid.UUID,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Retrieve a single source configuration by ID."""
    source = await SourceService.get_source(db, source_id)
    metrics_map = await SourceService.get_source_metrics_map(db, [source.id])
    return envelope(request, serialize_source(source, **metrics_map.get(source.id, {})))


@router.patch("/{source_id}", response_model=ApiResponse[SourceData])
async def update_source(
    request: Request,
    source_id: uuid.UUID,
    body: SourceUpdateRequest,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Update non-secret source configuration fields."""
    source = await SourceService.update_source(
        db,
        source_id,
        name=body.name,
        source_type=body.source_type,
        base_url=body.base_url,
        access_method=body.access_method,
        scan_interval_seconds=body.scan_interval_seconds,
        rate_limit_rpm=body.rate_limit_rpm,
        policy_evidence_url=body.policy_evidence_url,
        enabled=body.enabled,
        source_fit_status=body.source_fit_status,
        target_markets=body.target_markets,
        languages=body.languages,
        project_types_supported=body.project_types_supported,
        config_json=body.config_json,
        actor_id=operator.username,
        reason=body.reason,
        correlation_id=get_request_id(request),
    )
    await db.commit()
    await db.refresh(source)
    return envelope(request, serialize_source(source))


@router.post("/{source_id}/approve", response_model=ApiResponse[SourceData])
async def approve_source_route(
    request: Request,
    source_id: uuid.UUID,
    body: SourceApproveRequest,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Approve a source with mandatory policy evidence URL and audited operator identity."""
    source = await SourceService.get_source(db, source_id)
    await approve_source(
        db,
        source,
        policy_evidence_url=body.policy_evidence_url,
        actor_id=operator.username,
        reason=body.reason,
        enable=body.enable,
        correlation_id=get_request_id(request),
    )
    await db.commit()
    await db.refresh(source)
    return envelope(request, serialize_source(source))


@router.post("/{source_id}/pause", response_model=ApiResponse[SourceData])
async def pause_source_route(
    request: Request,
    source_id: uuid.UUID,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    body: SourceActionRequest | None = None,
) -> dict[str, Any]:
    """Pause discovery scheduling for a source."""
    source = await SourceService.get_source(db, source_id)
    await pause_source(
        db,
        source,
        actor_id=operator.username,
        reason=body.reason if body else None,
        correlation_id=get_request_id(request),
    )
    await db.commit()
    await db.refresh(source)
    return envelope(request, serialize_source(source))


@router.post("/{source_id}/block", response_model=ApiResponse[SourceData])
async def block_source_route(
    request: Request,
    source_id: uuid.UUID,
    body: SourceReasonRequest,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Block a source due to compliance or policy violation."""
    source = await SourceService.get_source(db, source_id)
    await block_source(
        db,
        source,
        actor_id=operator.username,
        reason=body.reason,
        correlation_id=get_request_id(request),
    )
    await db.commit()
    await db.refresh(source)
    return envelope(request, serialize_source(source))


@router.post("/{source_id}/review-due", response_model=ApiResponse[SourceData])
async def review_due_source_route(
    request: Request,
    source_id: uuid.UUID,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    body: SourceActionRequest | None = None,
) -> dict[str, Any]:
    """Mark a source REVIEW_DUE and pause it fail-closed until re-approved."""
    source = await SourceService.get_source(db, source_id)
    await mark_review_due(
        db,
        source,
        actor_id=operator.username,
        reason=(body.reason if body and body.reason else "Source policy re-review required"),
        correlation_id=get_request_id(request),
    )
    await db.commit()
    await db.refresh(source)
    return envelope(request, serialize_source(source))


@router.post("/{source_id}/scan", response_model=ApiResponse[SourceRunData])
async def scan_source_route(
    request: Request,
    source_id: uuid.UUID,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    body: SourceScanRequest | None = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> dict[str, Any]:
    """Trigger a manual source scan only if APPROVED, enabled, and discovery is not paused."""
    source = await SourceService.get_source(db, source_id)
    paused = await SchedulerService.is_discovery_paused(db, settings=settings)
    assert_source_scannable(source, discovery_paused=paused)

    lock_key: str | None = None
    if idempotency_key is not None and idempotency_key.strip():
        cleaned_key = idempotency_key.strip()
        if not _IDEMPOTENCY_PATTERN.match(cleaned_key):
            raise ValidationFailedError(
                "Idempotency-Key contains invalid characters or exceeds 128 characters.",
                details={"header": "Idempotency-Key"},
            )
        lock_key = build_idempotency_key("source_scan", str(source_id), cleaned_key)
        acquired = await _idempotency.acquire(lock_key, ttl_seconds=300)
        if not acquired:
            raise ConflictError(
                "Duplicate manual scan request detected for this Idempotency-Key.",
                details={"source_id": str(source_id)},
            )

    try:
        correlation_id = get_request_id(request)
        scan_opts = body or SourceScanRequest()
        try:
            adapter = build_adapter_for_source(source)
        except ValidationFailedError as exc:
            raise ValidationFailedError(
                f"ADAPTER_NOT_CONFIGURED: {exc.message}",
                details={**exc.details, "reason_code": "ADAPTER_NOT_CONFIGURED"},
            ) from exc

        runner = DiscoveryRunner(settings=settings)
        summary = await runner.run_source(
            db,
            source,
            adapter,
            page_limit=scan_opts.page_limit,
            max_pages=scan_opts.max_pages,
            discovery_paused=paused,
            actor_id=operator.username,
            correlation_id=correlation_id,
        )
        await db.commit()
        run = await db.get(SourceRun, summary.source_run_id)
        if run is None:
            raise RuntimeError(f"SourceRun {summary.source_run_id} missing after commit.")
        return envelope(request, _serialize_run(run))
    except Exception:
        if lock_key is not None:
            await _idempotency.release(lock_key)
        raise


@router.post("/{source_id}/import-alert", response_model=ApiResponse[SourceRunData])
async def import_source_alert(
    request: Request,
    source_id: uuid.UUID,
    body: SourceAlertImportRequest,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> dict[str, Any]:
    """Safely ingest pasted authorized saved-search/email alerts for approved sources."""
    source = await SourceService.get_source(db, source_id)
    if is_upwork_source(name=source.name, base_url=source.base_url):
        raise PolicyViolationError(
            "Upwork is permanently blocked by compliance policy and cannot import alerts.",
            details={"source_id": str(source.id), "policy_status": PolicyStatus.BLOCKED.value},
        )
    paused = await SchedulerService.is_discovery_paused(db, settings=settings)
    assert_source_scannable(source, discovery_paused=paused)
    if source.access_method not in {AccessMethod.AUTHORIZED_ALERT, AccessMethod.MANUAL_IMPORT}:
        raise PolicyViolationError(
            f"Source access_method '{source.access_method.value}' is not permitted for alert import.",
            details={
                "source_id": str(source.id),
                "access_method": source.access_method.value,
            },
        )

    lock_key: str | None = None
    if idempotency_key is not None and idempotency_key.strip():
        cleaned_key = idempotency_key.strip()
        if not _IDEMPOTENCY_PATTERN.match(cleaned_key):
            raise ValidationFailedError(
                "Idempotency-Key contains invalid characters or exceeds 128 characters.",
                details={"header": "Idempotency-Key"},
            )
        lock_key = build_idempotency_key("source_import_alert", str(source_id), cleaned_key)
        acquired = await _idempotency.acquire(lock_key, ttl_seconds=300)
        if not acquired:
            raise ConflictError(
                "Duplicate alert import request detected for this Idempotency-Key.",
                details={"source_id": str(source_id)},
            )

    try:
        correlation_id = get_request_id(request)
        raw_input: str | dict[str, Any] | list[Any]
        if body.items:
            raw_input = body.items
        elif _validate_alert_field_bounds(body.payload, field_name="payload"):
            raw_input = body.payload  # type: ignore[assignment]
        elif _validate_alert_field_bounds(
            body.raw_alert_payload, field_name="raw_alert_payload"
        ):
            raw_input = body.raw_alert_payload  # type: ignore[assignment]
        else:
            raw_input = body.content or ""

        try:
            parsed_items = parse_alert_email_payload(
                raw_input,
                base_url=source.base_url,
                source_name=source.name,
                resolve_dns=False,
            )
        except (ValueError, SSRFBlockedError) as exc:
            raise ValidationFailedError(
                f"Invalid alert payload: {exc}",
                details={"source_id": str(source.id)},
            ) from exc
        if not parsed_items:
            raise ValidationFailedError(
                "No valid alert items could be parsed from the provided alert payload.",
                details={"source_id": str(source.id)},
            )

        cleaned_alert_name = body.alert_name.strip() if body.alert_name and body.alert_name.strip() else None
        if cleaned_alert_name:
            for item in parsed_items:
                item.setdefault("alert_name", cleaned_alert_name)

        adapter_cfg = dict(source.config_json or {})
        if is_platform_messaging_only_source(
            name=source.name,
            base_url=source.base_url,
            config_json=adapter_cfg,
        ):
            adapter_cfg["platform_messaging_only"] = True

        adapter = AuthorizedAlertAdapter(
            source_id=source.id,
            base_url=source.base_url,
            config=adapter_cfg,
            items=parsed_items,
        )
        runner = DiscoveryRunner(settings=settings)
        summary = await runner.run_source(
            db,
            source,
            adapter,
            page_limit=100,
            max_pages=max(1, (len(parsed_items) + 99) // 100),
            discovery_paused=paused,
            actor_id=operator.username,
            correlation_id=correlation_id,
        )
        await record_audit_event(
            db,
            actor_type="OPERATOR",
            actor_id=operator.username,
            action="IMPORT_SOURCE_ALERT",
            entity_type="source",
            entity_id=str(source.id),
            before_json=None,
            after_json={
                "source_run_id": str(summary.source_run_id),
                "status": summary.status,
                "records_seen": summary.records_seen,
                "records_created": summary.records_created,
                "records_updated": summary.records_updated,
                "alert_name": cleaned_alert_name,
            },
            reason=(body.reason or "Operator imported authorized saved-search/email alert").strip(),
            correlation_id=correlation_id,
        )
        await db.commit()
        run = await db.get(SourceRun, summary.source_run_id)
        if run is None:
            raise RuntimeError(f"SourceRun {summary.source_run_id} missing after commit.")
        return envelope(request, _serialize_run(run))
    except Exception:
        if lock_key is not None:
            await _idempotency.release(lock_key)
        raise


@router.get("/{source_id}/runs", response_model=ApiResponse[list[SourceRunData]])
async def list_source_runs(
    request: Request,
    source_id: uuid.UUID,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> dict[str, Any]:
    """List scan execution history for a specific source."""
    offset = (page - 1) * page_size
    runs, total = await SourceService.list_runs(
        db,
        source_id,
        limit=page_size,
        offset=offset,
    )
    return envelope(
        request,
        [_serialize_run(run) for run in runs],
        page=page,
        page_size=page_size,
        total=total,
    )
