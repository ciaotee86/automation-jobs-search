"""Operational reporting, conversion funnel, and source/worker health aggregation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import uuid
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings, get_settings
from backend.core.errors import ValidationFailedError
from backend.core.logging import get_logger, redact_string
from backend.db.base import utc_now
from backend.db.models.enums import (
    ContactStatus,
    DraftStatus,
    EngagementModel,
    EngagementType,
    JobLifecycleStatus,
    OutreachMode,
    ReplyStatus,
    SourceFitStatus,
    SourceHealthStatus,
)
from backend.db.models.job import Job, JobAnalysis, PriorityQueueItem
from backend.db.models.operations import AuditEvent, DlqItem, SystemSetting
from backend.db.models.outreach import OutreachMessage
from backend.db.models.source import RawRecord, Source, SourceRun
from backend.modules.outreach.policy_gate import OutreachPolicyGate
from backend.modules.queueing.redis_client import RedisClientWrapper
from backend.modules.queueing.worker import WORKER_HEARTBEAT_KEY
from backend.modules.sources.policy import compute_recommended_source_fit_status

_RANGE_DELTAS: dict[str, timedelta] = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
    "90d": timedelta(days=90),
}

_QUALIFIED_STATUSES = (
    JobLifecycleStatus.QUALIFIED,
    JobLifecycleStatus.DEEP_ANALYSIS_PENDING,
    JobLifecycleStatus.DEEP_ANALYZED,
    JobLifecycleStatus.CONTACT_PENDING,
    JobLifecycleStatus.CONTACT_READY,
)


def resolve_time_range(range_key: str, *, now: datetime | None = None) -> tuple[str, datetime, datetime]:
    """Parse canonical time range key (24h/7d/30d/90d) into UTC start/end timestamps."""
    cleaned = (range_key or "7d").strip().lower()
    delta = _RANGE_DELTAS.get(cleaned)
    if delta is None:
        raise ValidationFailedError(
            f"Unsupported time range {range_key!r}; expected one of 24h, 7d, 30d, 90d."
        )
    end_dt = now or utc_now()
    if end_dt.tzinfo is None:
        end_dt = end_dt.replace(tzinfo=timezone.utc)
    else:
        end_dt = end_dt.astimezone(timezone.utc)
    return cleaned, end_dt - delta, end_dt


def _pct(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return round((numerator / denominator) * 100.0, 2)


def _extract_val(raw: Any) -> Any:
    if isinstance(raw, dict) and "value" in raw and len(raw) == 1:
        return raw["value"]
    return raw


class ReportingService:
    """Computes time-bounded dashboard KPIs, funnels, and health telemetry."""

    @staticmethod
    async def _load_runtime_posture(
        session: AsyncSession,
        *,
        settings: Settings | None = None,
    ) -> dict[str, Any]:
        cfg = settings or get_settings()
        rows = list((await session.execute(select(SystemSetting))).scalars().all())
        db_map = {row.key: _extract_val(row.value_json) for row in rows}

        effective_mode = OutreachPolicyGate.resolve_effective_mode(cfg, db_map)
        discovery_paused = bool(
            cfg.discovery_pause
            or db_map.get("discovery_paused", db_map.get("discovery_pause", False))
        )
        ai_paused = bool(
            cfg.ai_pause
            or db_map.get("ai_processing_paused", db_map.get("ai_pause", False))
        )
        global_send_pause = bool(
            cfg.outreach_global_pause
            or db_map.get("outreach_global_pause", True)
        )

        return {
            "sending_mode": effective_mode.value,
            "gmail_mcp_allow_send": bool(cfg.gmail_mcp_allow_send),
            "pauses": {
                "discovery_paused": discovery_paused,
                "ai_paused": ai_paused,
                "outreach_paused": global_send_pause,
                "global_send_pause": global_send_pause,
            },
        }

    @staticmethod
    async def _fetch_worker_heartbeat(settings: Settings) -> str | None:
        wrapper = RedisClientWrapper(
            settings.redis_url, connect_timeout=0.5, socket_timeout=0.5
        )
        try:
            if await wrapper.ping():
                return await wrapper.get(WORKER_HEARTBEAT_KEY)
            return None
        except Exception:
            return None
        finally:
            try:
                await wrapper.close()
            except Exception as close_exc:
                get_logger(__name__).debug(
                    "Ignored Redis close error during worker health check",
                    extra={"error_type": type(close_exc).__name__},
                )

    @staticmethod
    async def get_worker_health(
        session: AsyncSession,
        *,
        settings: Settings | None = None,
    ) -> list[dict[str, Any]]:
        cfg = settings or get_settings()
        posture = await ReportingService._load_runtime_posture(session, settings=cfg)
        pauses = posture["pauses"]

        heartbeat = await ReportingService._fetch_worker_heartbeat(cfg)
        day_start = utc_now().replace(hour=0, minute=0, second=0, microsecond=0)

        dlq_pending = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(DlqItem)
                    .where(DlqItem.status == "PENDING")
                )
            ).scalar_one()
            or 0
        )
        queue_depth = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(PriorityQueueItem)
                    .where(
                        PriorityQueueItem.status.in_(
                            ["QUEUED", "DEEP_ANALYSIS_PENDING"]
                        )
                    )
                )
            ).scalar_one()
            or 0
        )
        runs_today = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(SourceRun)
                    .where(SourceRun.started_at >= day_start)
                )
            ).scalar_one()
            or 0
        )
        analyses_today = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(JobAnalysis)
                    .where(JobAnalysis.created_at >= day_start)
                )
            ).scalar_one()
            or 0
        )
        sent_today = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(OutreachMessage)
                    .where(
                        OutreachMessage.draft_status == DraftStatus.SENT,
                        OutreachMessage.sent_at >= day_start,
                    )
                )
            ).scalar_one()
            or 0
        )

        base_worker_status = "OK" if heartbeat else "DEGRADED"
        base_detail = (
            f"Heartbeat recorded at {heartbeat}"
            if heartbeat
            else "No active Redis worker heartbeat detected"
        )

        return [
            {
                "name": "discovery",
                "status": "PAUSED" if pauses["discovery_paused"] else base_worker_status,
                "last_heartbeat_at": heartbeat,
                "queue_depth": 0,
                "processed_today": runs_today,
                "dlq_pending": dlq_pending,
                "detail": "Discovery globally paused" if pauses["discovery_paused"] else base_detail,
            },
            {
                "name": "ai_analysis",
                "status": "PAUSED" if pauses["ai_paused"] else base_worker_status,
                "last_heartbeat_at": heartbeat,
                "queue_depth": queue_depth,
                "processed_today": analyses_today,
                "dlq_pending": dlq_pending,
                "detail": "AI processing globally paused" if pauses["ai_paused"] else base_detail,
            },
            {
                "name": "outreach_sync",
                "status": "PAUSED" if pauses["global_send_pause"] else base_worker_status,
                "last_heartbeat_at": heartbeat,
                "queue_depth": 0,
                "processed_today": sent_today,
                "dlq_pending": dlq_pending,
                "detail": (
                    f"Mode={posture['sending_mode']}, global_pause={pauses['global_send_pause']}"
                ),
            },
        ]

    @staticmethod
    async def get_source_health(
        session: AsyncSession,
        *,
        range_key: str = "7d",
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        _, range_start, range_end = resolve_time_range(range_key, now=now)
        sources = list(
            (await session.execute(select(Source).order_by(Source.name.asc())))
            .scalars()
            .all()
        )
        if not sources:
            return []

        source_ids = [src.id for src in sources]
        lifecycle_counts = (
            await session.execute(
                select(
                    Job.primary_source_id,
                    Job.lifecycle_status,
                    func.count(Job.id),
                )
                .where(
                    Job.primary_source_id.in_(source_ids),
                    Job.created_at >= range_start,
                    Job.created_at <= range_end,
                )
                .group_by(Job.primary_source_id, Job.lifecycle_status)
            )
        ).all()

        discovered_by_src: dict[uuid.UUID, int] = {}
        qualified_by_src: dict[uuid.UUID, int] = {}
        rejected_by_src: dict[uuid.UUID, int] = {}
        for src_id, lc_status, cnt in lifecycle_counts:
            c = int(cnt or 0)
            discovered_by_src[src_id] = discovered_by_src.get(src_id, 0) + c
            if lc_status in _QUALIFIED_STATUSES:
                qualified_by_src[src_id] = qualified_by_src.get(src_id, 0) + c
            elif lc_status == JobLifecycleStatus.REJECTED:
                rejected_by_src[src_id] = rejected_by_src.get(src_id, 0) + c

        emp_rejected_rows = (
            await session.execute(
                select(Job.primary_source_id, func.count(Job.id))
                .where(
                    Job.primary_source_id.in_(source_ids),
                    Job.created_at >= range_start,
                    Job.created_at <= range_end,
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

        runs = list(
            (
                await session.execute(
                    select(SourceRun)
                    .where(
                        SourceRun.source_id.in_(source_ids),
                        SourceRun.started_at >= range_start,
                        SourceRun.started_at <= range_end,
                    )
                    .order_by(SourceRun.started_at.desc())
                )
            )
            .scalars()
            .all()
        )
        runs_by_src: dict[uuid.UUID, list[SourceRun]] = {}
        for run in runs:
            runs_by_src.setdefault(run.source_id, []).append(run)

        results: list[dict[str, Any]] = []
        for src in sources:
            discovered_count = discovered_by_src.get(src.id, 0)
            qualified_count = qualified_by_src.get(src.id, 0)
            rejected_count = rejected_by_src.get(src.id, 0)
            emp_rejected_count = emp_rejected_by_src.get(src.id, 0)
            src_runs = runs_by_src.get(src.id, [])
            total_runs = len(src_runs)
            failed_runs = sum(1 for r in src_runs if r.status == "FAILED")
            raw_error = next((r.error_summary for r in src_runs if r.error_summary), None)
            recent_error = redact_string(raw_error) if raw_error else None
            qual_rate_pct = _pct(qualified_count, discovered_count)
            emp_rej_rate_pct = _pct(emp_rejected_count, discovered_count)
            recommended_fit = compute_recommended_source_fit_status(
                total_jobs=discovered_count,
                qualified_count=qualified_count,
                employee_rejected_count=emp_rejected_count,
                qualification_rate_pct=qual_rate_pct,
                employee_rejection_rate_pct=emp_rej_rate_pct,
            )
            explicit_fit = getattr(src, "source_fit_status", SourceFitStatus.UNKNOWN) or SourceFitStatus.UNKNOWN
            effective_fit = (
                explicit_fit
                if explicit_fit != SourceFitStatus.UNKNOWN
                else recommended_fit
            )

            results.append(
                {
                    "source_id": str(src.id),
                    "name": src.name,
                    "source_type": src.source_type.value,
                    "access_method": src.access_method.value,
                    "policy_status": src.policy_status.value,
                    "enabled": bool(src.enabled),
                    "health_status": src.health_status.value,
                    "source_fit_status": effective_fit.value,
                    "recommended_source_fit_status": recommended_fit.value,
                    "target_markets": list(getattr(src, "target_markets_json", None) or []),
                    "languages": list(getattr(src, "languages_json", None) or []),
                    "project_types_supported": list(getattr(src, "project_types_json", None) or []),
                    "last_attempt_at": src.last_attempt_at.isoformat() if src.last_attempt_at else None,
                    "last_success_at": src.last_success_at.isoformat() if src.last_success_at else None,
                    "next_scan_at": src.next_scan_at.isoformat() if src.next_scan_at else None,
                    "discovered_count": discovered_count,
                    "qualified_count": qualified_count,
                    "rejected_count": rejected_count,
                    "employee_rejected_count": emp_rejected_count,
                    "qualification_rate_pct": qual_rate_pct,
                    "noise_rate_pct": _pct(rejected_count, discovered_count),
                    "employee_rejection_rate_pct": emp_rej_rate_pct,
                    "failure_rate_pct": _pct(failed_runs, total_runs),
                    "estimated_cost_usd": 0.0,
                    "recent_error": recent_error,
                }
            )
        return results

    @staticmethod
    async def _compute_core_counts(
        session: AsyncSession,
        *,
        range_start: datetime,
        range_end: datetime,
    ) -> dict[str, int]:
        raw_count = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(RawRecord)
                    .where(
                        RawRecord.retrieved_at >= range_start,
                        RawRecord.retrieved_at <= range_end,
                    )
                )
            ).scalar_one()
            or 0
        )
        all_jobs_count = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Job)
                    .where(
                        Job.created_at >= range_start,
                        Job.created_at <= range_end,
                    )
                )
            ).scalar_one()
            or 0
        )
        discovered_jobs = max(raw_count, all_jobs_count)

        unique_jobs = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Job)
                    .where(
                        Job.created_at >= range_start,
                        Job.created_at <= range_end,
                        Job.merged_into_job_id.is_(None),
                    )
                )
            ).scalar_one()
            or 0
        )
        qualified_jobs = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Job)
                    .where(
                        Job.created_at >= range_start,
                        Job.created_at <= range_end,
                        Job.merged_into_job_id.is_(None),
                        Job.lifecycle_status.in_(_QUALIFIED_STATUSES),
                    )
                )
            ).scalar_one()
            or 0
        )
        gmail_ready_jobs = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Job)
                    .where(
                        Job.created_at >= range_start,
                        Job.created_at <= range_end,
                        Job.merged_into_job_id.is_(None),
                        Job.contact_status == ContactStatus.GMAIL_READY,
                    )
                )
            ).scalar_one()
            or 0
        )
        platform_only_jobs = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Job)
                    .where(
                        Job.created_at >= range_start,
                        Job.created_at <= range_end,
                        Job.merged_into_job_id.is_(None),
                        Job.contact_status == ContactStatus.PLATFORM_ONLY,
                    )
                )
            ).scalar_one()
            or 0
        )

        # Strict separation: drafts_created counts created drafts; emails_sent counts ONLY SENT rows.
        drafts_created = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(OutreachMessage)
                    .where(
                        OutreachMessage.created_at >= range_start,
                        OutreachMessage.created_at <= range_end,
                    )
                )
            ).scalar_one()
            or 0
        )
        emails_sent = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(OutreachMessage)
                    .where(
                        OutreachMessage.draft_status == DraftStatus.SENT,
                        OutreachMessage.sent_at.is_not(None),
                        OutreachMessage.sent_at >= range_start,
                        OutreachMessage.sent_at <= range_end,
                    )
                )
            ).scalar_one()
            or 0
        )
        replies_total = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(OutreachMessage)
                    .where(
                        OutreachMessage.reply_status != ReplyStatus.NONE,
                        OutreachMessage.updated_at >= range_start,
                        OutreachMessage.updated_at <= range_end,
                    )
                )
            ).scalar_one()
            or 0
        )
        positive_replies = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(OutreachMessage)
                    .where(
                        OutreachMessage.reply_status == ReplyStatus.POSITIVE,
                        OutreachMessage.updated_at >= range_start,
                        OutreachMessage.updated_at <= range_end,
                    )
                )
            ).scalar_one()
            or 0
        )
        projects_won = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(AuditEvent)
                    .where(
                        AuditEvent.action == "PROJECT_WON",
                        AuditEvent.created_at >= range_start,
                        AuditEvent.created_at <= range_end,
                    )
                )
            ).scalar_one()
            or 0
        )

        return {
            "discovered_jobs": discovered_jobs,
            "unique_jobs": unique_jobs,
            "qualified_jobs": qualified_jobs,
            "gmail_ready_jobs": gmail_ready_jobs,
            "platform_only_jobs": platform_only_jobs,
            "drafts_created": drafts_created,
            "emails_sent": emails_sent,
            "replies_total": replies_total,
            "positive_replies": positive_replies,
            "projects_won": projects_won,
        }

    @staticmethod
    async def get_summary(
        session: AsyncSession,
        *,
        range_key: str = "7d",
        settings: Settings | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        cfg = settings or get_settings()
        cleaned_range, range_start, range_end = resolve_time_range(range_key, now=now)
        counts = await ReportingService._compute_core_counts(
            session, range_start=range_start, range_end=range_end
        )
        posture = await ReportingService._load_runtime_posture(session, settings=cfg)
        workers = await ReportingService.get_worker_health(session, settings=cfg)

        alerts: list[dict[str, Any]] = []
        if posture["sending_mode"] == OutreachMode.SHADOW.value:
            alerts.append(
                {
                    "id": "alert-shadow-mode",
                    "severity": "INFO",
                    "code": "SHADOW_MODE_ACTIVE",
                    "message": "Shadow Mode is active: drafts are generated for review, outbound sends are blocked.",
                    "href": "/outreach",
                    "created_at": range_end.isoformat(),
                }
            )

        dlq_pending = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(DlqItem)
                    .where(DlqItem.status == "PENDING")
                )
            ).scalar_one()
            or 0
        )
        if dlq_pending > 0:
            alerts.append(
                {
                    "id": "alert-dlq-pending",
                    "severity": "WARNING",
                    "code": "DLQ_ITEMS_PENDING",
                    "message": f"{dlq_pending} failed worker task(s) require DLQ review.",
                    "href": "/settings",
                    "created_at": range_end.isoformat(),
                }
            )

        failed_sources = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Source)
                    .where(Source.health_status == SourceHealthStatus.FAILED)
                )
            ).scalar_one()
            or 0
        )
        if failed_sources > 0:
            alerts.append(
                {
                    "id": "alert-failed-sources",
                    "severity": "DANGER",
                    "code": "SOURCES_FAILED",
                    "message": f"{failed_sources} source(s) reported FAILED health status.",
                    "href": "/sources",
                    "created_at": range_end.isoformat(),
                }
            )

        return {
            "time_range": cleaned_range,
            "range_start_utc": range_start.isoformat(),
            "range_end_utc": range_end.isoformat(),
            **counts,
            "sending_mode": posture["sending_mode"],
            "gmail_mcp_allow_send": posture["gmail_mcp_allow_send"],
            "pauses": posture["pauses"],
            "workers": workers,
            "alerts": alerts,
        }

    @staticmethod
    async def get_funnel(
        session: AsyncSession,
        *,
        range_key: str = "7d",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        cleaned_range, range_start, range_end = resolve_time_range(range_key, now=now)
        c = await ReportingService._compute_core_counts(
            session, range_start=range_start, range_end=range_end
        )

        stages = [
            {
                "key": "discovered",
                "label": "Jobs Discovered",
                "count": c["discovered_jobs"],
                "denominator_count": c["discovered_jobs"],
                "denominator_label": "Discovered",
                "conversion_rate_pct": 100.0 if c["discovered_jobs"] > 0 else 0.0,
                "note": "Raw captured job records in time window",
            },
            {
                "key": "unique",
                "label": "Unique Jobs",
                "count": c["unique_jobs"],
                "denominator_count": c["discovered_jobs"],
                "denominator_label": "Discovered",
                "conversion_rate_pct": _pct(c["unique_jobs"], c["discovered_jobs"]),
                "note": "After evidence-preserving deduplication",
            },
            {
                "key": "qualified",
                "label": "Qualified Jobs",
                "count": c["qualified_jobs"],
                "denominator_count": c["unique_jobs"],
                "denominator_label": "Unique Jobs",
                "conversion_rate_pct": _pct(c["qualified_jobs"], c["unique_jobs"]),
                "note": "Passed eligibility & deterministic rubric (Priority/Review)",
            },
            {
                "key": "gmail_ready",
                "label": "Gmail Ready",
                "count": c["gmail_ready_jobs"],
                "denominator_count": c["qualified_jobs"],
                "denominator_label": "Qualified Jobs",
                "conversion_rate_pct": _pct(c["gmail_ready_jobs"], c["qualified_jobs"]),
                "note": "Evidence-backed & MX-validated Gmail contact",
            },
            {
                "key": "drafts_created",
                "label": "Drafts Created",
                "count": c["drafts_created"],
                "denominator_count": c["gmail_ready_jobs"],
                "denominator_label": "Gmail Ready",
                "conversion_rate_pct": _pct(c["drafts_created"], c["gmail_ready_jobs"]),
                "note": "Stored drafts only (never counted as sent emails)",
            },
            {
                "key": "emails_sent",
                "label": "Emails Sent",
                "count": c["emails_sent"],
                "denominator_count": c["drafts_created"],
                "denominator_label": "Drafts Created",
                "conversion_rate_pct": _pct(c["emails_sent"], c["drafts_created"]),
                "note": "Transmitted via Gmail after all 13 policy gates",
            },
            {
                "key": "replies",
                "label": "Replies",
                "count": c["replies_total"],
                "denominator_count": c["emails_sent"],
                "denominator_label": "Emails Sent",
                "conversion_rate_pct": _pct(c["replies_total"], c["emails_sent"]),
                "note": "All matched inbound thread replies",
            },
            {
                "key": "positive_replies",
                "label": "Positive Replies",
                "count": c["positive_replies"],
                "denominator_count": c["replies_total"],
                "denominator_label": "Replies",
                "conversion_rate_pct": _pct(c["positive_replies"], c["replies_total"]),
                "note": "Interested / next-step replies",
            },
            {
                "key": "projects_won",
                "label": "Projects Won",
                "count": c["projects_won"],
                "denominator_count": c["positive_replies"],
                "denominator_label": "Positive Replies",
                "conversion_rate_pct": _pct(c["projects_won"], c["positive_replies"]),
                "note": "Confirmed won engagements",
            },
        ]

        return {
            "time_range": cleaned_range,
            "range_start_utc": range_start.isoformat(),
            "range_end_utc": range_end.isoformat(),
            "stages": stages,
            "drafts_created": c["drafts_created"],
            "emails_sent": c["emails_sent"],
            "gmail_ready_jobs": c["gmail_ready_jobs"],
            "platform_only_jobs": c["platform_only_jobs"],
        }
