"""Persistent priority queue ranking and daily Deep-Analysis quota allocator."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings, get_settings
from backend.db.base import utc_now
from backend.db.models.enums import AnalysisKind, DemandType, JobLifecycleStatus
from backend.db.models.job import Job, JobAnalysis, JobScore, PriorityQueueItem
from backend.db.models.operations import SystemSetting
from backend.db.models.source import Source
from backend.modules.audit.service import record_audit_event
from backend.modules.eligibility.lifecycle import transition_job_lifecycle


@dataclass(slots=True)
class PriorityQueueEntryView:
    """Joined projection of a PriorityQueueItem with job title and source name."""

    item: PriorityQueueItem
    job_title: str
    source_name: str | None


@dataclass(slots=True)
class PriorityQueuePage:
    """Paginated Priority Queue snapshot including daily Deep-Analysis quota metrics."""

    entries: list[PriorityQueueEntryView]
    total: int
    daily_quota_limit: int
    daily_quota_used: int
    daily_quota_remaining: int


def _utc_day_start(now: datetime | None = None) -> datetime:
    ref = now or utc_now()
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    else:
        ref = ref.astimezone(timezone.utc)
    return ref.replace(hour=0, minute=0, second=0, microsecond=0)


def _extract_setting_value(raw: Any) -> Any:
    if isinstance(raw, dict) and "value" in raw and len(raw) == 1:
        return raw["value"]
    return raw


class PriorityQueueService:
    """Manages ranked qualified job overflow and daily Deep-Analysis quota allocation."""

    @staticmethod
    async def get_daily_quota_limit(
        session: AsyncSession,
        *,
        settings: Settings | None = None,
    ) -> int:
        cfg = settings or get_settings()
        row = (
            await session.execute(
                select(SystemSetting).where(
                    SystemSetting.key == "deep_analysis_daily_quota"
                )
            )
        ).scalar_one_or_none()
        if row is not None:
            raw_val = _extract_setting_value(row.value_json)
            try:
                return max(0, int(raw_val))
            except (TypeError, ValueError):
                pass
        return max(0, int(cfg.deep_analysis_daily_quota))

    @staticmethod
    async def count_daily_quota_used(
        session: AsyncSession,
        *,
        now: datetime | None = None,
    ) -> int:
        day_start = _utc_day_start(now)
        completed_job_ids = set(
            (
                await session.execute(
                    select(JobAnalysis.job_id).where(
                        JobAnalysis.analysis_kind == AnalysisKind.DEEP_ANALYSIS,
                        JobAnalysis.created_at >= day_start,
                    )
                )
            )
            .scalars()
            .all()
        )
        pending_job_ids = set(
            (
                await session.execute(
                    select(PriorityQueueItem.job_id).where(
                        PriorityQueueItem.status == "DEEP_ANALYSIS_PENDING",
                        PriorityQueueItem.scheduled_at >= day_start,
                    )
                )
            )
            .scalars()
            .all()
        )
        return len(completed_job_ids | pending_job_ids)

    @staticmethod
    async def rerank_queue(session: AsyncSession) -> list[PriorityQueueItem]:
        """Recompute deterministic 1..N priority_rank across active QUEUED items (ACTIVE before POTENTIAL)."""
        stmt = (
            select(PriorityQueueItem, Job.demand_type)
            .join(Job, PriorityQueueItem.job_id == Job.id)
            .where(PriorityQueueItem.status == "QUEUED")
        )
        rows = (await session.execute(stmt)).all()

        _demand_rank = {
            DemandType.ACTIVE: 0,
            DemandType.POTENTIAL: 1,
            DemandType.UNKNOWN: 2,
        }

        def _sort_key(row: tuple[PriorityQueueItem, DemandType]) -> tuple[Any, ...]:
            item, demand_type = row
            if not isinstance(demand_type, DemandType):
                try:
                    demand_type = DemandType(str(demand_type))
                except ValueError:
                    demand_type = DemandType.UNKNOWN
            freshness = item.freshness_at
            if freshness is not None:
                if freshness.tzinfo is None:
                    freshness = freshness.replace(tzinfo=timezone.utc)
                freshness_ts = freshness.timestamp()
            else:
                freshness_ts = 0.0
            created = item.created_at
            created_ts = created.timestamp() if created is not None else 0.0
            return (
                _demand_rank.get(demand_type, 2),
                -Decimal(item.score_snapshot),
                -Decimal(item.evidence_confidence),
                -freshness_ts,
                created_ts,
                str(item.job_id),
            )

        rows.sort(key=_sort_key)
        queued_items: list[PriorityQueueItem] = []
        for idx, (item, _) in enumerate(rows, start=1):
            item.priority_rank = idx
            queued_items.append(item)
        await session.flush()
        return queued_items

    @staticmethod
    async def enqueue_job(
        session: AsyncSession,
        job: Job,
        *,
        score_snapshot: Decimal | float | None = None,
        evidence_confidence: Decimal | float | None = None,
        freshness_at: datetime | None = None,
        commit: bool = False,
    ) -> PriorityQueueItem:
        """Add or update a qualified job in the persistent priority queue and rerank."""
        resolved_score: Decimal
        if score_snapshot is not None:
            resolved_score = Decimal(str(score_snapshot)).quantize(Decimal("0.01"))
        else:
            latest_score = (
                await session.execute(
                    select(JobScore)
                    .where(JobScore.job_id == job.id)
                    .order_by(JobScore.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            resolved_score = (
                Decimal(latest_score.total_score)
                if latest_score is not None
                else Decimal("0.00")
            )

        resolved_conf: Decimal
        if evidence_confidence is not None:
            resolved_conf = Decimal(str(evidence_confidence)).quantize(Decimal("0.001"))
        else:
            resolved_conf = Decimal(job.availability_confidence or Decimal("0.000"))
        resolved_conf = max(Decimal("0.000"), min(Decimal("1.000"), resolved_conf))

        resolved_freshness = freshness_at or job.last_activity_at or job.posted_at or job.created_at

        existing = (
            await session.execute(
                select(PriorityQueueItem).where(PriorityQueueItem.job_id == job.id)
            )
        ).scalar_one_or_none()

        if existing is not None:
            existing.score_snapshot = resolved_score
            existing.evidence_confidence = resolved_conf
            existing.freshness_at = resolved_freshness
            if existing.status not in {"DEEP_ANALYSIS_PENDING", "COMPLETED"}:
                existing.status = "QUEUED"
                existing.scheduled_at = None
            item = existing
        else:
            item = PriorityQueueItem(
                job_id=job.id,
                priority_rank=1,
                score_snapshot=resolved_score,
                evidence_confidence=resolved_conf,
                freshness_at=resolved_freshness,
                status="QUEUED",
            )
            session.add(item)

        await session.flush()
        await PriorityQueueService.rerank_queue(session)

        if commit:
            await session.commit()
            await session.refresh(item)
        return item

    @staticmethod
    async def allocate_daily_deep_analysis(
        session: AsyncSession,
        *,
        settings: Settings | None = None,
        now: datetime | None = None,
        actor_id: str = "priority_queue_allocator",
        correlation_id: str | None = None,
        commit: bool = False,
    ) -> list[PriorityQueueItem]:
        """Promote top-ranked QUEUED jobs up to the remaining daily Deep-Analysis quota."""
        check_time = now or utc_now()
        if check_time.tzinfo is None:
            check_time = check_time.replace(tzinfo=timezone.utc)

        await PriorityQueueService.rerank_queue(session)
        daily_limit = await PriorityQueueService.get_daily_quota_limit(
            session, settings=settings
        )
        daily_used = await PriorityQueueService.count_daily_quota_used(
            session, now=check_time
        )
        remaining = max(0, daily_limit - daily_used)
        if remaining == 0:
            return []

        candidates = list(
            (
                await session.execute(
                    select(PriorityQueueItem)
                    .where(PriorityQueueItem.status == "QUEUED")
                    .order_by(
                        PriorityQueueItem.priority_rank.asc(),
                        PriorityQueueItem.created_at.asc(),
                    )
                    .limit(remaining)
                )
            )
            .scalars()
            .all()
        )

        allocated: list[PriorityQueueItem] = []
        for item in candidates:
            job = await session.get(Job, item.job_id)
            if job is None:
                continue
            item.status = "DEEP_ANALYSIS_PENDING"
            item.scheduled_at = check_time

            if job.lifecycle_status == JobLifecycleStatus.QUALIFIED:
                await transition_job_lifecycle(
                    session,
                    job,
                    JobLifecycleStatus.DEEP_ANALYSIS_PENDING,
                    actor_type="SYSTEM",
                    actor_id=actor_id,
                    reason="Allocated daily Deep-Analysis quota slot.",
                    correlation_id=correlation_id,
                    extra_after={
                        "priority_rank": item.priority_rank,
                        "daily_quota_limit": daily_limit,
                    },
                )
            else:
                await record_audit_event(
                    session,
                    actor_type="SYSTEM",
                    actor_id=actor_id,
                    action="DEEP_ANALYSIS_QUOTA_ALLOCATED",
                    entity_type="job",
                    entity_id=str(job.id),
                    after_json={
                        "queue_item_id": str(item.id),
                        "priority_rank": item.priority_rank,
                        "status": item.status,
                    },
                    reason="Allocated daily Deep-Analysis quota slot.",
                    correlation_id=correlation_id,
                )

            allocated.append(item)

        await session.flush()
        await PriorityQueueService.rerank_queue(session)

        if commit:
            await session.commit()

        return allocated

    @staticmethod
    async def enqueue_for_deep_analysis(
        session: AsyncSession,
        job: Job,
        *,
        scheduled_at: datetime | None = None,
        commit: bool = False,
    ) -> PriorityQueueItem:
        """Upsert a PriorityQueueItem into DEEP_ANALYSIS_PENDING for manual/DLQ deep analysis."""
        now_dt = scheduled_at or utc_now()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=timezone.utc)

        latest_score = (
            await session.execute(
                select(JobScore)
                .where(JobScore.job_id == job.id)
                .order_by(JobScore.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        resolved_score = (
            Decimal(latest_score.total_score)
            if latest_score is not None
            else Decimal("0.00")
        )
        resolved_conf = max(
            Decimal("0.000"),
            min(Decimal("1.000"), Decimal(job.availability_confidence or Decimal("0.000"))),
        )
        resolved_freshness = job.last_activity_at or job.posted_at or job.created_at

        existing = (
            await session.execute(
                select(PriorityQueueItem).where(PriorityQueueItem.job_id == job.id)
            )
        ).scalar_one_or_none()

        if existing is not None:
            existing.status = "DEEP_ANALYSIS_PENDING"
            existing.scheduled_at = now_dt
            existing.score_snapshot = resolved_score
            existing.evidence_confidence = resolved_conf
            existing.freshness_at = resolved_freshness
            item = existing
        else:
            item = PriorityQueueItem(
                job_id=job.id,
                priority_rank=1,
                score_snapshot=resolved_score,
                evidence_confidence=resolved_conf,
                freshness_at=resolved_freshness,
                status="DEEP_ANALYSIS_PENDING",
                scheduled_at=now_dt,
            )
            session.add(item)

        await session.flush()
        await PriorityQueueService.rerank_queue(session)
        if commit:
            await session.commit()
            await session.refresh(item)
        return item

    @staticmethod
    async def mark_completed(
        session: AsyncSession,
        job_id: uuid.UUID,
        *,
        status: str = "COMPLETED",
    ) -> PriorityQueueItem | None:
        item = (
            await session.execute(
                select(PriorityQueueItem).where(PriorityQueueItem.job_id == job_id)
            )
        ).scalar_one_or_none()
        if item is not None:
            item.status = status
            await session.flush()
        return item

    @staticmethod
    async def list_queue(
        session: AsyncSession,
        *,
        status: str | None = None,
        page: int = 1,
        page_size: int = 25,
        settings: Settings | None = None,
        now: datetime | None = None,
    ) -> PriorityQueuePage:
        stmt = (
            select(PriorityQueueItem, Job.title, Source.name)
            .join(Job, PriorityQueueItem.job_id == Job.id)
            .outerjoin(Source, Job.primary_source_id == Source.id)
        )
        count_stmt = select(func.count()).select_from(PriorityQueueItem)

        if status and status.strip():
            normalized = status.strip().upper()
            stmt = stmt.where(PriorityQueueItem.status == normalized)
            count_stmt = count_stmt.where(PriorityQueueItem.status == normalized)

        total = int((await session.execute(count_stmt)).scalar_one() or 0)
        offset = max(0, (page - 1) * page_size)
        rows = (
            await session.execute(
                stmt.order_by(
                    PriorityQueueItem.priority_rank.asc(),
                    PriorityQueueItem.score_snapshot.desc(),
                )
                .offset(offset)
                .limit(page_size)
            )
        ).all()

        entries = [
            PriorityQueueEntryView(
                item=row[0],
                job_title=str(row[1]),
                source_name=str(row[2]) if row[2] is not None else None,
            )
            for row in rows
        ]

        daily_limit = await PriorityQueueService.get_daily_quota_limit(
            session, settings=settings
        )
        daily_used = await PriorityQueueService.count_daily_quota_used(session, now=now)
        remaining = max(0, daily_limit - daily_used)

        return PriorityQueuePage(
            entries=entries,
            total=total,
            daily_quota_limit=daily_limit,
            daily_quota_used=daily_used,
            daily_quota_remaining=remaining,
        )
