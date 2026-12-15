"""Source Registry CRUD service with non-secret validation and policy enforcement."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import NotFoundError, PolicyViolationError
from backend.db.base import utc_now
from backend.db.models import Job, Source, SourceRun
from backend.db.models.enums import (
    AccessMethod,
    EngagementModel,
    EngagementType,
    JobLifecycleStatus,
    PolicyStatus,
    SourceFitStatus,
    SourceHealthStatus,
    SourceType,
)
from backend.integrations.source_adapters.ssrf import validate_outbound_url_strict
from backend.modules.audit.service import record_audit_event
from backend.modules.sources.policy import (
    compute_recommended_source_fit_status,
    is_platform_messaging_only_source,
    is_upwork_source,
    serialize_source,
)

_QUALIFIED_JOB_STATUSES = (
    JobLifecycleStatus.QUALIFIED,
    JobLifecycleStatus.DEEP_ANALYSIS_PENDING,
    JobLifecycleStatus.DEEP_ANALYZED,
    JobLifecycleStatus.CONTACT_PENDING,
    JobLifecycleStatus.CONTACT_READY,
)

_SENSITIVE_CONFIG_FRAGMENTS = (
    "secret",
    "token",
    "password",
    "api_key",
    "apikey",
    "private_key",
    "credential",
    "encryption_key",
    "authorization",
)


def _assert_no_secrets_in_config(config: Any, *, path: str = "") -> None:
    if isinstance(config, dict):
        for key, value in config.items():
            key_str = str(key)
            lowered = key_str.strip().lower()
            full_path = f"{path}.{key_str}" if path else key_str
            if any(frag in lowered for frag in _SENSITIVE_CONFIG_FRAGMENTS):
                raise PolicyViolationError(
                    "Secrets and credentials must not be stored in source config_json.",
                    details={"rejected_key": full_path},
                )
            _assert_no_secrets_in_config(value, path=full_path)
    elif isinstance(config, list):
        for idx, item in enumerate(config):
            _assert_no_secrets_in_config(item, path=f"{path}[{idx}]")


class SourceService:
    """Service layer for Source Registry CRUD and run history queries."""

    @staticmethod
    async def list_sources(
        session: AsyncSession,
        *,
        policy_status: PolicyStatus | None = None,
        enabled: bool | None = None,
        source_type: SourceType | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[Source], int]:
        stmt = select(Source)
        count_stmt = select(func.count()).select_from(Source)

        if policy_status is not None:
            stmt = stmt.where(Source.policy_status == policy_status)
            count_stmt = count_stmt.where(Source.policy_status == policy_status)
        if enabled is not None:
            stmt = stmt.where(Source.enabled == enabled)
            count_stmt = count_stmt.where(Source.enabled == enabled)
        if source_type is not None:
            stmt = stmt.where(Source.source_type == source_type)
            count_stmt = count_stmt.where(Source.source_type == source_type)

        total = int((await session.execute(count_stmt)).scalar_one() or 0)
        rows = list(
            (
                await session.execute(
                    stmt.order_by(Source.created_at.desc()).offset(offset).limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return rows, total

    @staticmethod
    async def get_source(session: AsyncSession, source_id: uuid.UUID) -> Source:
        source = await session.get(Source, source_id)
        if source is None:
            raise NotFoundError(f"Source {source_id} not found.")
        return source

    @staticmethod
    async def create_source(
        session: AsyncSession,
        *,
        name: str,
        source_type: SourceType,
        base_url: str,
        access_method: AccessMethod,
        scan_interval_seconds: int = 3600,
        rate_limit_rpm: int | None = None,
        policy_evidence_url: str | None = None,
        source_fit_status: SourceFitStatus = SourceFitStatus.UNKNOWN,
        target_markets: list[str] | None = None,
        languages: list[str] | None = None,
        project_types_supported: list[str] | None = None,
        config_json: dict[str, Any] | None = None,
        actor_id: str = "operator",
        reason: str = "Registered candidate source for policy review",
        correlation_id: str | None = None,
    ) -> Source:
        """Create a source starting strictly in PENDING_REVIEW (or BLOCKED for Upwork), enabled=False."""
        validated_url = validate_outbound_url_strict(base_url)
        validated_evidence = (
            validate_outbound_url_strict(policy_evidence_url)
            if policy_evidence_url and policy_evidence_url.strip()
            else None
        )
        safe_cfg = dict(config_json or {})
        _assert_no_secrets_in_config(safe_cfg)
        if is_platform_messaging_only_source(
            name=name, base_url=validated_url, config_json=safe_cfg
        ):
            safe_cfg["platform_messaging_only"] = True

        upwork_blocked = is_upwork_source(name=name, base_url=validated_url)
        initial_policy = PolicyStatus.BLOCKED if upwork_blocked else PolicyStatus.PENDING_REVIEW
        initial_health = SourceHealthStatus.PAUSED if upwork_blocked else SourceHealthStatus.HEALTHY

        source = Source(
            name=name.strip(),
            source_type=source_type,
            base_url=validated_url,
            access_method=access_method,
            policy_status=initial_policy,
            policy_evidence_url=validated_evidence,
            policy_reviewed_by="system_policy_guard" if upwork_blocked else None,
            policy_reviewed_at=utc_now() if upwork_blocked else None,
            enabled=False,
            scan_interval_seconds=scan_interval_seconds,
            rate_limit_rpm=rate_limit_rpm,
            health_status=initial_health,
            source_fit_status=source_fit_status,
            target_markets_json=[str(x).strip() for x in (target_markets or []) if str(x).strip()],
            languages_json=[str(x).strip() for x in (languages or []) if str(x).strip()],
            project_types_json=[
                str(x).strip() for x in (project_types_supported or []) if str(x).strip()
            ],
            config_json=safe_cfg,
        )
        session.add(source)
        await session.flush()
        await session.refresh(source)

        await record_audit_event(
            session,
            actor_type="OPERATOR",
            actor_id=actor_id.strip() or "operator",
            action="BLOCK_SOURCE" if upwork_blocked else "CREATE_SOURCE",
            entity_type="source",
            entity_id=str(source.id),
            before_json=None,
            after_json=serialize_source(source),
            reason="Upwork is permanently blocked by compliance policy." if upwork_blocked else reason,
            correlation_id=correlation_id,
        )
        return source

    @staticmethod
    async def update_source(
        session: AsyncSession,
        source_id: uuid.UUID,
        *,
        name: str | None = None,
        source_type: SourceType | None = None,
        base_url: str | None = None,
        access_method: AccessMethod | None = None,
        scan_interval_seconds: int | None = None,
        rate_limit_rpm: int | None = None,
        policy_evidence_url: str | None = None,
        enabled: bool | None = None,
        source_fit_status: SourceFitStatus | None = None,
        target_markets: list[str] | None = None,
        languages: list[str] | None = None,
        project_types_supported: list[str] | None = None,
        config_json: dict[str, Any] | None = None,
        actor_id: str = "operator",
        reason: str = "Updated source configuration",
        correlation_id: str | None = None,
    ) -> Source:
        source = await SourceService.get_source(session, source_id)
        before_snapshot = serialize_source(source)

        next_name = name.strip() if name is not None else source.name
        next_url = validate_outbound_url_strict(base_url) if base_url is not None else source.base_url
        was_approved = source.policy_status == PolicyStatus.APPROVED
        url_modified = base_url is not None and next_url != source.base_url
        method_modified = access_method is not None and access_method != source.access_method
        was_platform_only = is_platform_messaging_only_source(
            name=source.name,
            base_url=source.base_url,
            config_json=dict(source.config_json or {}),
        )

        if config_json is not None:
            _assert_no_secrets_in_config(config_json)
            next_cfg = dict(config_json)
            if was_platform_only or is_platform_messaging_only_source(
                name=next_name, base_url=next_url, config_json=next_cfg
            ):
                next_cfg["platform_messaging_only"] = True
            source.config_json = next_cfg
        elif is_platform_messaging_only_source(name=next_name, base_url=next_url):
            next_cfg = dict(source.config_json or {})
            next_cfg["platform_messaging_only"] = True
            source.config_json = next_cfg

        if source_fit_status is not None:
            source.source_fit_status = source_fit_status
        if target_markets is not None:
            source.target_markets_json = [str(x).strip() for x in target_markets if str(x).strip()]
        if languages is not None:
            source.languages_json = [str(x).strip() for x in languages if str(x).strip()]
        if project_types_supported is not None:
            source.project_types_json = [
                str(x).strip() for x in project_types_supported if str(x).strip()
            ]

        if policy_evidence_url is not None:
            source.policy_evidence_url = (
                validate_outbound_url_strict(policy_evidence_url)
                if policy_evidence_url.strip()
                else None
            )

        if name is not None:
            source.name = next_name
        if source_type is not None:
            source.source_type = source_type
        if base_url is not None:
            source.base_url = next_url
        if access_method is not None:
            source.access_method = access_method
        if scan_interval_seconds is not None:
            source.scan_interval_seconds = scan_interval_seconds
        if rate_limit_rpm is not None:
            source.rate_limit_rpm = rate_limit_rpm

        if is_upwork_source(name=next_name, base_url=next_url):
            source.policy_status = PolicyStatus.BLOCKED
            source.enabled = False
            source.health_status = SourceHealthStatus.PAUSED
            source.next_scan_at = None
        else:
            if was_approved and (url_modified or method_modified):
                source.policy_status = PolicyStatus.REVIEW_DUE
                source.enabled = False
                source.health_status = SourceHealthStatus.PAUSED
                source.next_scan_at = None

            if enabled is not None:
                if enabled and source.policy_status != PolicyStatus.APPROVED:
                    raise PolicyViolationError(
                        "Cannot enable source unless policy_status is APPROVED.",
                        details={
                            "source_id": str(source.id),
                            "policy_status": source.policy_status.value,
                        },
                    )
                source.enabled = enabled
                if enabled:
                    source.health_status = SourceHealthStatus.HEALTHY
                    source.consecutive_failures = 0
                    if source.next_scan_at is None:
                        source.next_scan_at = utc_now()
                else:
                    source.health_status = SourceHealthStatus.PAUSED
                    source.next_scan_at = None

        await session.flush()
        await session.refresh(source)

        await record_audit_event(
            session,
            actor_type="OPERATOR",
            actor_id=actor_id.strip() or "operator",
            action="UPDATE_SOURCE",
            entity_type="source",
            entity_id=str(source.id),
            before_json=before_snapshot,
            after_json=serialize_source(source),
            reason=reason,
            correlation_id=correlation_id,
        )
        return source

    @staticmethod
    async def list_runs(
        session: AsyncSession,
        source_id: uuid.UUID,
        *,
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[SourceRun], int]:
        await SourceService.get_source(session, source_id)
        stmt = select(SourceRun).where(SourceRun.source_id == source_id)
        count_stmt = select(func.count()).select_from(SourceRun).where(SourceRun.source_id == source_id)

        total = int((await session.execute(count_stmt)).scalar_one() or 0)
        rows = list(
            (
                await session.execute(
                    stmt.order_by(SourceRun.started_at.desc()).offset(offset).limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return rows, total

    @staticmethod
    async def get_source_metrics_map(
        session: AsyncSession,
        source_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, dict[str, Any]]:
        """Batch-compute qualification, noise, failure, employee-rejection rates, and fit status per source."""
        if not source_ids:
            return {}

        lifecycle_counts = (
            await session.execute(
                select(
                    Job.primary_source_id,
                    Job.lifecycle_status,
                    func.count(Job.id),
                )
                .where(Job.primary_source_id.in_(source_ids))
                .group_by(Job.primary_source_id, Job.lifecycle_status)
            )
        ).all()

        discovered_by_src: dict[uuid.UUID, int] = {}
        qualified_by_src: dict[uuid.UUID, int] = {}
        rejected_by_src: dict[uuid.UUID, int] = {}
        for src_id, lc_status, cnt in lifecycle_counts:
            c = int(cnt or 0)
            discovered_by_src[src_id] = discovered_by_src.get(src_id, 0) + c
            if lc_status in _QUALIFIED_JOB_STATUSES:
                qualified_by_src[src_id] = qualified_by_src.get(src_id, 0) + c
            elif lc_status == JobLifecycleStatus.REJECTED:
                rejected_by_src[src_id] = rejected_by_src.get(src_id, 0) + c

        emp_rejected_rows = (
            await session.execute(
                select(Job.primary_source_id, func.count(Job.id))
                .where(
                    Job.primary_source_id.in_(source_ids),
                    Job.lifecycle_status == JobLifecycleStatus.REJECTED,
                    or_(
                        Job.engagement_model == EngagementModel.EMPLOYEE,
                        Job.engagement_type == EngagementType.FULL_TIME,
                    ),
                )
                .group_by(Job.primary_source_id)
            )
        ).all()
        emp_rejected_by_src: dict[uuid.UUID, int] = {
            src_id: int(cnt or 0) for src_id, cnt in emp_rejected_rows
        }

        source_fit_rows = (
            await session.execute(
                select(Source.id, Source.source_fit_status).where(Source.id.in_(source_ids))
            )
        ).all()
        explicit_fit_by_src = {sid: fit for sid, fit in source_fit_rows}

        run_counts = (
            await session.execute(
                select(
                    SourceRun.source_id,
                    SourceRun.status,
                    func.count(),
                )
                .where(SourceRun.source_id.in_(source_ids))
                .group_by(SourceRun.source_id, SourceRun.status)
            )
        ).all()

        total_runs_by_src: dict[uuid.UUID, int] = {}
        failed_runs_by_src: dict[uuid.UUID, int] = {}
        for src_id, run_status, cnt in run_counts:
            c = int(cnt or 0)
            total_runs_by_src[src_id] = total_runs_by_src.get(src_id, 0) + c
            if run_status == "FAILED":
                failed_runs_by_src[src_id] = failed_runs_by_src.get(src_id, 0) + c

        def _pct(num: int, den: int) -> float:
            if den <= 0:
                return 0.0
            return round((num / den) * 100.0, 2)

        metrics: dict[uuid.UUID, dict[str, Any]] = {}
        for sid in source_ids:
            disc = discovered_by_src.get(sid, 0)
            qual = qualified_by_src.get(sid, 0)
            rej = rejected_by_src.get(sid, 0)
            emp_rej = emp_rejected_by_src.get(sid, 0)
            tot_r = total_runs_by_src.get(sid, 0)
            fail_r = failed_runs_by_src.get(sid, 0)
            qual_pct = _pct(qual, disc)
            emp_pct = _pct(emp_rej, disc)
            recommended_fit = compute_recommended_source_fit_status(
                total_jobs=disc,
                qualified_count=qual,
                employee_rejected_count=emp_rej,
                qualification_rate_pct=qual_pct,
                employee_rejection_rate_pct=emp_pct,
            )
            explicit_fit = explicit_fit_by_src.get(sid, SourceFitStatus.UNKNOWN)
            effective_fit = (
                explicit_fit
                if explicit_fit not in {None, SourceFitStatus.UNKNOWN}
                else recommended_fit
            )
            metrics[sid] = {
                "qualification_rate_pct": qual_pct,
                "noise_rate_pct": _pct(rej, disc),
                "failure_rate_pct": _pct(fail_r, tot_r),
                "employee_rejection_rate_pct": emp_pct,
                "source_fit_status": effective_fit,
            }
        return metrics
