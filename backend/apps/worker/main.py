"""ARQ WorkerSettings entrypoint and scheduled pipeline tick handlers."""

from __future__ import annotations

import math
import uuid
from typing import Any, Literal

from arq import cron
from sqlalchemy import delete, select

from backend.core.config import Settings, get_settings
from backend.core.errors import ConflictError, PolicyViolationError
from backend.core.logging import get_logger, redact_string
from backend.db.base import utc_now
from backend.db.models.capability import Capability
from backend.db.models.enums import AnalysisKind, ContactStatus, JobLifecycleStatus
from backend.db.models.job import Job, JobAnalysis, JobEvidence, PriorityQueueItem
from backend.db.models.operations import DlqItem, SystemSetting
from backend.db.models.outreach import Contact, OutreachMessage
from backend.db.models.source import RawRecord, Source
from backend.db.session import get_session_factory
from backend.integrations.gemini.client import GeminiClient, GoogleGenAIClient
from backend.integrations.gemini.pool import build_gemini_client
from backend.integrations.gmail.client import GoogleGmailClient
from backend.integrations.source_adapters.registry import build_adapter_for_source
from backend.modules.analysis.batcher import DynamicBatcher
from backend.modules.analysis.deep_analyzer import DeepAnalyzer
from backend.modules.analysis.processor import (
    BatchAnalysisProcessor,
    _format_capability_catalog,
)
from backend.modules.analysis.schemas import JobAnalysisInputItem
from backend.modules.audit.service import record_audit_event
from backend.modules.contacts.service import ContactService
from backend.modules.discovery.runner import DiscoveryRunner
from backend.modules.discovery.scheduler import SchedulerService
from backend.modules.outreach.drafter import OutreachDrafter
from backend.modules.outreach.reply_sync import ReplySyncService
from backend.modules.qualification.service import QualificationService
from backend.modules.queueing.dlq import DlqService
from backend.modules.queueing.priority_queue import PriorityQueueService
from backend.modules.queueing.worker import (
    parse_redis_settings,
    shutdown,
    startup,
    worker_heartbeat,
)

logger = get_logger(__name__)
_DEFAULT_GOOGLE_GENAI_CLIENT = GoogleGenAIClient


def _build_worker_gemini_client(cfg: Settings, ctx: dict[str, Any]) -> GeminiClient:
    """Return rotating pool client while preserving test monkeypatches on GoogleGenAIClient."""
    if GoogleGenAIClient is not _DEFAULT_GOOGLE_GENAI_CLIENT:
        return GoogleGenAIClient(settings=cfg)
    return build_gemini_client(cfg, redis_client=ctx.get("redis_wrapper"))


def _resolve_classifier_v2_mode(cfg: Settings) -> str:
    mode = str(getattr(cfg, "classifier_v2_mode", "shadow") or "shadow").strip().lower()
    return mode if mode in {"off", "shadow", "active"} else "shadow"


async def _run_shadow_v2_batch(
    session: Any,
    gemini_client: GeminiClient,
    items: list[JobAnalysisInputItem],
    *,
    capabilities: list[Capability],
    context_label: str,
) -> None:
    """Best-effort isolated v2 shadow extraction without failing v1 or mutating Job rows."""
    if not items:
        return
    try:
        async with session.begin_nested():
            shadow_batcher = DynamicBatcher.for_schema_version("v2")
            shadow_processor = BatchAnalysisProcessor(
                gemini_client,
                batcher=shadow_batcher,
                schema_version="v2",
            )
            extra_context_tokens = (
                math.ceil(
                    len(_format_capability_catalog(capabilities))
                    / shadow_batcher.chars_per_token
                )
                if capabilities
                else 0
            )
            for sub_batch in shadow_batcher.create_batches(
                items,
                extra_context_tokens=extra_context_tokens,
            ):
                await shadow_processor.process_batch_once(
                    session,
                    sub_batch,
                    capabilities=capabilities,
                    shadow_mode=True,
                    update_job_fields=False,
                )
    except Exception as exc:
        logger.warning(
            "Shadow v2 batch analysis failed; keeping primary v1 results",
            extra={
                "context": context_label,
                "item_count": len(items),
                "error_type": type(exc).__name__,
            },
        )


def _extract_setting(raw: Any) -> Any:
    if isinstance(raw, dict) and "value" in raw and len(raw) == 1:
        return raw["value"]
    return raw


async def _is_ai_paused(session: Any, settings: Settings) -> bool:
    if settings.ai_pause:
        return True
    rows = (
        await session.execute(
            select(SystemSetting).where(
                SystemSetting.key.in_(("ai_processing_paused", "ai_pause"))
            )
        )
    ).scalars().all()
    return any(bool(_extract_setting(r.value_json)) for r in rows)


async def run_discovery_tick(ctx: dict[str, Any]) -> dict[str, Any]:
    """Select due APPROVED sources and run discovery unless discovery_paused is true."""
    await worker_heartbeat(ctx)
    cfg: Settings = ctx.get("settings") or get_settings()
    if not bool(getattr(cfg, "worker_enable_discovery", True)):
        logger.info("Discovery tick skipped: worker_enable_discovery is false")
        return {"status": "disabled", "sources_scanned": 0}

    factory = get_session_factory()
    async with factory() as session:
        if await SchedulerService.is_discovery_paused(session, settings=cfg):
            logger.info("Discovery tick skipped: discovery is paused")
            return {"status": "paused", "sources_scanned": 0}

        due_sources = await SchedulerService.select_due_sources(
            session, limit=25, settings=cfg
        )
        due_source_ids = [s.id for s in due_sources]

    sources_scanned = 0
    errors = 0
    runner = DiscoveryRunner(settings=cfg, redis_wrapper=ctx.get("redis_wrapper"))
    for source_id in due_source_ids:
        async with factory() as src_session:
            try:
                src = await src_session.get(Source, source_id)
                if src is None:
                    continue
                adapter = build_adapter_for_source(src)
                await runner.run_source(
                    src_session,
                    src,
                    adapter,
                    discovery_paused=False,
                    actor_id="worker_discovery_tick",
                )
                await src_session.commit()
                sources_scanned += 1
            except ConflictError as exc:
                await src_session.rollback()
                details = getattr(exc, "details", None) or {}
                if details.get("lock_key"):
                    logger.info(
                        "Discovery tick skipped source: scan lock already held",
                        extra={"entity_id": str(source_id)},
                    )
                else:
                    errors += 1
                    logger.warning(
                        "Discovery tick hit unexpected ConflictError",
                        extra={
                            "entity_id": str(source_id),
                            "error_code": getattr(exc, "code", "CONFLICT"),
                        },
                    )
            except Exception as exc:
                await src_session.rollback()
                errors += 1
                logger.warning(
                    "Discovery tick failed for source",
                    extra={
                        "entity_id": str(source_id),
                        "error_type": type(exc).__name__,
                    },
                )

    return {"status": "ok", "sources_scanned": sources_scanned, "errors": errors}


async def run_ai_batch_tick(ctx: dict[str, Any]) -> dict[str, Any]:
    """Run dynamic batch AI analysis on PREFILTERED jobs and score results."""
    await worker_heartbeat(ctx)
    cfg: Settings = ctx.get("settings") or get_settings()
    if not bool(getattr(cfg, "worker_enable_ai_batch", True)):
        logger.info("AI batch tick skipped: worker_enable_ai_batch is false")
        return {"status": "disabled", "processed": 0}
    if not cfg.get_gemini_api_keys():
        logger.info("AI batch tick skipped: Gemini API keys not configured")
        return {"status": "unconfigured", "processed": 0}

    factory = get_session_factory()
    async with factory() as session:
        if await _is_ai_paused(session, cfg):
            logger.info("AI batch tick skipped: ai_processing_paused is true")
            return {"status": "paused", "processed": 0}

        max_jobs = max(1, min(30, int(getattr(cfg, "ai_batch_max_jobs", 10))))
        jobs = list(
            (
                await session.execute(
                    select(Job)
                    .where(
                        Job.lifecycle_status.in_(
                            [
                                JobLifecycleStatus.PREFILTERED,
                                JobLifecycleStatus.ANALYSIS_PENDING,
                            ]
                        )
                    )
                    .order_by(Job.created_at.asc())
                    .limit(max_jobs)
                )
            )
            .scalars()
            .all()
        )
        if not jobs:
            return {"status": "idle", "processed": 0}

        capabilities = list(
            (
                await session.execute(
                    select(Capability).where(Capability.active.is_(True))
                )
            )
            .scalars()
            .all()
        )
        items = [
            JobAnalysisInputItem(
                job_id=j.id,
                source_id=j.primary_source_id,
                title=j.title,
                description=j.description,
            )
            for j in jobs
        ]
        BATCH_COMMIT_SIZE = 5
        v2_mode = _resolve_classifier_v2_mode(cfg)
        gemini_client = _build_worker_gemini_client(cfg, ctx)
        primary_schema: Literal["v1", "v2"] = "v2" if v2_mode == "active" else "v1"
        processor = BatchAnalysisProcessor(
            gemini_client,
            batcher=DynamicBatcher.for_schema_version(primary_schema),
            schema_version=primary_schema,
        )
        total_succeeded = 0
        total_ai_failed = 0

        for idx in range(0, len(items), BATCH_COMMIT_SIZE):
            chunk = items[idx : idx + BATCH_COMMIT_SIZE]
            summary = await processor.process_with_retries(
                session,
                chunk,
                capabilities=capabilities,
                commit=False,
                shadow_mode=False,
            )

            for job_id in summary.succeeded_ids:
                await QualificationService.score_job(session, job_id, settings=cfg)

            if v2_mode == "shadow" and summary.succeeded_ids:
                succeeded_set = set(summary.succeeded_ids)
                shadow_items = [item for item in chunk if item.job_id in succeeded_set]
                await _run_shadow_v2_batch(
                    session,
                    gemini_client,
                    shadow_items,
                    capabilities=capabilities,
                    context_label="run_ai_batch_tick",
                )

            await session.commit()
            total_succeeded += len(summary.succeeded_ids)
            total_ai_failed += len(summary.ai_failed_ids)

        return {
            "status": "ok",
            "succeeded": total_succeeded,
            "ai_failed": total_ai_failed,
        }


async def run_deep_analysis_tick(ctx: dict[str, Any]) -> dict[str, Any]:
    """Allocate daily Deep-Analysis quota and process DEEP_ANALYSIS_PENDING jobs."""
    await worker_heartbeat(ctx)
    cfg: Settings = ctx.get("settings") or get_settings()
    if not bool(getattr(cfg, "worker_enable_deep_analysis", True)):
        logger.info("Deep analysis tick skipped: worker_enable_deep_analysis is false")
        return {"status": "disabled", "analyzed": 0}
    if not cfg.get_gemini_api_keys():
        logger.info("Deep analysis tick skipped: Gemini API keys not configured")
        return {"status": "unconfigured", "analyzed": 0}

    factory = get_session_factory()
    analyzed_count = 0
    async with factory() as session:
        if await _is_ai_paused(session, cfg):
            logger.info("Deep analysis tick skipped: ai_processing_paused is true")
            return {"status": "paused", "analyzed": 0}

        await PriorityQueueService.allocate_daily_deep_analysis(
            session, settings=cfg, actor_id="worker_deep_analysis_tick", commit=True
        )
        pending_items = list(
            (
                await session.execute(
                    select(PriorityQueueItem)
                    .where(PriorityQueueItem.status == "DEEP_ANALYSIS_PENDING")
                    .order_by(PriorityQueueItem.priority_rank.asc())
                    .limit(10)
                )
            )
            .scalars()
            .all()
        )
        if not pending_items:
            await session.commit()
            return {"status": "idle", "analyzed": 0}

        capabilities = list(
            (
                await session.execute(
                    select(Capability).where(Capability.active.is_(True))
                )
            )
            .scalars()
            .all()
        )
        lang_row = (
            await session.execute(
                select(SystemSetting).where(SystemSetting.key == "language_preference")
            )
        ).scalar_one_or_none()
        raw_lang = (
            _extract_setting(lang_row.value_json)
            if lang_row is not None
            else cfg.language_preference
        )
        target_lang = "vi" if str(raw_lang or "").strip().lower() == "vi" else "en"

        gemini_client = _build_worker_gemini_client(cfg, ctx)
        analyzer = DeepAnalyzer(gemini_client)
        drafter = OutreachDrafter(gemini_client, settings=cfg)

        for pq_item in pending_items:
            job = await session.get(Job, pq_item.job_id)
            if job is None:
                continue
            evidences = list(
                (
                    await session.execute(
                        select(JobEvidence).where(JobEvidence.job_id == job.id)
                    )
                )
                .scalars()
                .all()
            )
            initial = (
                await session.execute(
                    select(JobAnalysis)
                    .where(
                        JobAnalysis.job_id == job.id,
                        JobAnalysis.analysis_kind == AnalysisKind.INITIAL_BATCH,
                    )
                    .order_by(JobAnalysis.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            deep_result = None
            try:
                async with session.begin_nested():
                    deep_result = await analyzer.analyze_job(
                        session,
                        job,
                        evidences=evidences,
                        capabilities=capabilities,
                        initial_analysis=initial,
                    )
                    await ContactService.discover_and_persist_contacts(session, job)
                    await PriorityQueueService.mark_completed(
                        session, job.id, status="COMPLETED"
                    )
                analyzed_count += 1
            except Exception as exc:
                await PriorityQueueService.mark_completed(
                    session, job.id, status="FAILED"
                )
                prev_status = (
                    job.lifecycle_status.value
                    if hasattr(job.lifecycle_status, "value")
                    else str(job.lifecycle_status)
                )
                job.lifecycle_status = JobLifecycleStatus.AI_FAILED
                safe_err = redact_string(
                    str(exc), extra_secrets=cfg.iter_secret_values()
                )[:2000]
                await record_audit_event(
                    session,
                    actor_type="SYSTEM",
                    actor_id="worker_deep_analysis_tick",
                    action="JOB_AI_FAILED",
                    entity_type="job",
                    entity_id=str(job.id),
                    before_json={"lifecycle_status": prev_status},
                    after_json={"lifecycle_status": JobLifecycleStatus.AI_FAILED.value},
                    reason=safe_err,
                )
                await DlqService.enqueue_item(
                    session,
                    queue_name="ai_analysis",
                    task_name="deep_analysis",
                    entity_type="job",
                    entity_id=str(job.id),
                    idempotency_key=f"deep_analysis:{job.id}:{pq_item.id}",
                    payload={
                        "job_id": str(job.id),
                        "priority_queue_item_id": str(pq_item.id),
                        "error_type": type(exc).__name__,
                    },
                    error_code=getattr(exc, "code", None) or "DEEP_ANALYSIS_FAILED",
                    error_message=safe_err,
                    retry_count=1,
                )
                logger.warning(
                    "Deep analysis failed for queued job",
                    extra={"entity_id": str(job.id), "error_type": type(exc).__name__},
                )
                await session.commit()
                continue

            # Auto-draft outreach for CONTACT_READY + GMAIL_READY jobs without an existing draft
            if (
                job.lifecycle_status == JobLifecycleStatus.CONTACT_READY
                and job.contact_status == ContactStatus.GMAIL_READY
            ):
                existing_draft = (
                    await session.execute(
                        select(OutreachMessage.id)
                        .where(OutreachMessage.job_id == job.id)
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if existing_draft is None:
                    gmail_contact = (
                        await session.execute(
                            select(Contact)
                            .where(
                                Contact.job_id == job.id,
                                Contact.contact_status == ContactStatus.GMAIL_READY,
                            )
                            .order_by(Contact.created_at.asc())
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    if gmail_contact is not None:
                        refreshed_evidences = list(
                            (
                                await session.execute(
                                    select(JobEvidence).where(JobEvidence.job_id == job.id)
                                )
                            )
                            .scalars()
                            .all()
                        )
                        try:
                            await drafter.generate_draft(
                                session,
                                job=job,
                                contact=gmail_contact,
                                evidences=refreshed_evidences or evidences,
                                capabilities=capabilities,
                                language=target_lang,
                                deep_analysis=deep_result.analysis if deep_result else None,
                                commit=False,
                            )
                        except Exception as draft_exc:
                            logger.warning(
                                "Automatic outreach draft generation failed after deep analysis",
                                extra={
                                    "entity_id": str(job.id),
                                    "error_type": type(draft_exc).__name__,
                                    "error_code": getattr(draft_exc, "code", None),
                                },
                            )

            await session.commit()

    return {"status": "ok", "analyzed": analyzed_count}


async def run_gmail_reply_sync_tick(ctx: dict[str, Any]) -> dict[str, Any]:
    """Synchronize Gmail threads for sent outreach, handle opt-outs, and stop follow-ups."""
    await worker_heartbeat(ctx)
    cfg: Settings = ctx.get("settings") or get_settings()
    if not bool(getattr(cfg, "worker_enable_reply_sync", True)):
        logger.info("Gmail reply sync tick skipped: worker_enable_reply_sync is false")
        return {"status": "disabled", "threads_checked": 0}
    try:
        gmail_client = GoogleGmailClient.from_settings(cfg)
    except PolicyViolationError:
        logger.info("Gmail reply sync tick skipped: Gmail OAuth2 not configured")
        return {"status": "unconfigured", "threads_checked": 0}

    factory = get_session_factory()
    async with factory() as session:
        summary = await ReplySyncService.sync_all_sent_threads(
            session, gmail_client, settings=cfg, commit=True
        )
    return {
        "status": "ok",
        "threads_checked": summary.threads_checked,
        "replies_detected": summary.replies_detected,
        "opt_outs_suppressed": summary.opt_outs_suppressed,
        "follow_ups_cancelled": summary.follow_ups_cancelled,
    }


async def run_retention_cleanup_tick(ctx: dict[str, Any]) -> dict[str, Any]:
    """Delete expired RawRecord payloads whose retention_expires_at has passed."""
    await worker_heartbeat(ctx)
    cfg: Settings = ctx.get("settings") or get_settings()
    if not bool(getattr(cfg, "worker_enable_retention", True)):
        logger.info("Retention cleanup tick skipped: worker_enable_retention is false")
        return {"status": "disabled", "deleted_raw_records": 0}
    now = utc_now()
    factory = get_session_factory()
    async with factory() as session:
        result = await session.execute(
            delete(RawRecord).where(
                RawRecord.retention_expires_at.is_not(None),
                RawRecord.retention_expires_at < now,
            )
        )
        deleted_count = int(getattr(result, "rowcount", 0) or 0)
        await session.commit()

    logger.info(
        "Retention cleanup tick completed",
        extra={"deleted_raw_records": deleted_count},
    )
    return {"status": "ok", "deleted_raw_records": deleted_count}


async def run_dlq_retry_tick(ctx: dict[str, Any]) -> dict[str, Any]:
    """Process DLQ items marked RETRYING and transition them to RESOLVED or back to PENDING."""
    await worker_heartbeat(ctx)
    cfg: Settings = ctx.get("settings") or get_settings()
    if not bool(getattr(cfg, "worker_enable_dlq_retry", True)):
        logger.info("DLQ retry tick skipped: worker_enable_dlq_retry is false")
        return {"status": "disabled", "resolved": 0, "failed": 0}
    factory = get_session_factory()
    resolved_count = 0
    requeued_count = 0

    async with factory() as session:
        retrying_items = list(
            (
                await session.execute(
                    select(DlqItem)
                    .where(DlqItem.status == "RETRYING")
                    .order_by(DlqItem.updated_at.asc())
                    .limit(20)
                )
            )
            .scalars()
            .all()
        )
        if not retrying_items:
            return {"status": "idle", "resolved": 0, "failed": 0}

        capabilities = list(
            (
                await session.execute(
                    select(Capability).where(Capability.active.is_(True))
                )
            )
            .scalars()
            .all()
        )

        for dlq_item in retrying_items:
            task = (dlq_item.task_name or "").strip().lower()
            try:
                if task in {"ai_initial_batch_analysis", "analyze_job_batch"}:
                    if not cfg.get_gemini_api_keys():
                        raise RuntimeError("Gemini API keys not configured for DLQ retry.")
                    job_id = uuid.UUID(str(dlq_item.entity_id))
                    job = await session.get(Job, job_id)
                    if job is None:
                        raise ValueError(f"Job {dlq_item.entity_id} not found.")
                    v2_mode = _resolve_classifier_v2_mode(cfg)
                    gemini_client = _build_worker_gemini_client(cfg, ctx)
                    primary_schema: Literal["v1", "v2"] = "v2" if v2_mode == "active" else "v1"
                    input_item = JobAnalysisInputItem(
                        job_id=job.id,
                        source_id=job.primary_source_id,
                        title=job.title,
                        description=job.description,
                    )
                    processor = BatchAnalysisProcessor(
                        gemini_client,
                        batcher=DynamicBatcher.for_schema_version(primary_schema),
                        schema_version=primary_schema,
                    )
                    summary = await processor.process_with_retries(
                        session,
                        [input_item],
                        capabilities=capabilities,
                        max_retries=1,
                        commit=False,
                        shadow_mode=False,
                    )
                    if job.id not in summary.succeeded_ids:
                        raise RuntimeError("Batch analysis retry did not succeed.")
                    await QualificationService.score_job(session, job.id, settings=cfg)
                    if v2_mode == "shadow":
                        await _run_shadow_v2_batch(
                            session,
                            gemini_client,
                            [input_item],
                            capabilities=capabilities,
                            context_label="run_dlq_retry_tick",
                        )
                elif task == "deep_analysis":
                    if not cfg.get_gemini_api_keys():
                        raise RuntimeError("Gemini API keys not configured for DLQ retry.")
                    job_id = uuid.UUID(str(dlq_item.entity_id))
                    job = await session.get(Job, job_id)
                    if job is None:
                        raise ValueError(f"Job {dlq_item.entity_id} not found.")
                    evidences = list(
                        (
                            await session.execute(
                                select(JobEvidence).where(JobEvidence.job_id == job.id)
                            )
                        )
                        .scalars()
                        .all()
                    )
                    initial = (
                        await session.execute(
                            select(JobAnalysis)
                            .where(
                                JobAnalysis.job_id == job.id,
                                JobAnalysis.analysis_kind == AnalysisKind.INITIAL_BATCH,
                            )
                            .order_by(JobAnalysis.created_at.desc())
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    await DeepAnalyzer(_build_worker_gemini_client(cfg, ctx)).analyze_job(
                        session,
                        job,
                        evidences=evidences,
                        capabilities=capabilities,
                        initial_analysis=initial,
                    )
                    await ContactService.discover_and_persist_contacts(session, job)
                    await PriorityQueueService.mark_completed(
                        session, job.id, status="COMPLETED"
                    )
                elif task == "generate_outreach_draft":
                    if not cfg.get_gemini_api_keys():
                        raise RuntimeError("Gemini API keys not configured for DLQ retry.")
                    job_id = uuid.UUID(str(dlq_item.entity_id))
                    job = await session.get(Job, job_id)
                    if job is None:
                        raise ValueError(f"Job {dlq_item.entity_id} not found.")
                    contact = (
                        await session.execute(
                            select(Contact)
                            .where(
                                Contact.job_id == job.id,
                                Contact.contact_status == ContactStatus.GMAIL_READY,
                            )
                            .order_by(Contact.created_at.asc())
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    if contact is None:
                        raise ValueError("No GMAIL_READY contact available for job.")
                    evidences = list(
                        (
                            await session.execute(
                                select(JobEvidence).where(JobEvidence.job_id == job.id)
                            )
                        )
                        .scalars()
                        .all()
                    )
                    await OutreachDrafter(
                        _build_worker_gemini_client(cfg, ctx), settings=cfg
                    ).generate_draft(
                        session,
                        job=job,
                        contact=contact,
                        evidences=evidences,
                        capabilities=capabilities,
                        language="vi" if cfg.language_preference == "vi" else "en",
                    )
                elif task == "scan_source":
                    raw_sid = dlq_item.entity_id or (dlq_item.payload_json or {}).get("source_id")
                    source = await session.get(Source, uuid.UUID(str(raw_sid)))
                    if source is None:
                        raise ValueError(f"Source {raw_sid} not found.")
                    adapter = build_adapter_for_source(source)
                    runner = DiscoveryRunner(
                        settings=cfg, redis_wrapper=ctx.get("redis_wrapper")
                    )
                    await runner.run_source(
                        session,
                        source,
                        adapter,
                        discovery_paused=False,
                        actor_id="worker_dlq_retry_tick",
                    )
                else:
                    raise ValueError(f"Unsupported DLQ task '{dlq_item.task_name}'.")

                dlq_item.status = "RESOLVED"
                dlq_item.resolved_at = utc_now()
                dlq_item.resolved_by = "worker_dlq_retry_tick"
                resolved_count += 1
            except Exception as exc:
                dlq_item.status = "PENDING"
                dlq_item.error_code = getattr(exc, "code", None) or type(exc).__name__[:64]
                dlq_item.error_message = redact_string(
                    str(exc), extra_secrets=cfg.iter_secret_values()
                )[:2000]
                requeued_count += 1

        await session.commit()

    return {"status": "ok", "resolved": resolved_count, "failed": requeued_count}


class WorkerSettings:
    """Production ARQ WorkerSettings registering all periodic pipeline ticks."""

    redis_settings = parse_redis_settings()
    functions = [
        worker_heartbeat,
        run_discovery_tick,
        run_ai_batch_tick,
        run_deep_analysis_tick,
        run_gmail_reply_sync_tick,
        run_retention_cleanup_tick,
        run_dlq_retry_tick,
    ]
    cron_jobs = [
        cron(worker_heartbeat, second={0, 30}, run_at_startup=True),
        cron(run_discovery_tick, minute={0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55}),
        cron(run_ai_batch_tick, minute={2, 12, 22, 32, 42, 52}),
        cron(run_deep_analysis_tick, hour=3, minute=15),
        cron(run_gmail_reply_sync_tick, minute={7, 22, 37, 52}),
        cron(run_retention_cleanup_tick, hour=3, minute=0),
        cron(run_dlq_retry_tick, minute={4, 19, 34, 49}),
    ]
    on_startup = startup
    on_shutdown = shutdown
    max_jobs = get_settings().queue_concurrency
    job_timeout = 900
    max_tries = 3
    retry_jobs = True
