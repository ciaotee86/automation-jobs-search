"""End-to-end ingestion pipeline wiring RawRecord -> Normalization -> Deduplication -> Eligibility."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import Job, RawRecord, Source
from backend.db.models.enums import JobLifecycleStatus
from backend.integrations.source_adapters.base import AdapterItemDTO
from backend.modules.eligibility.evaluator import EligibilityEvaluator
from backend.modules.normalization.deduplicator import DeduplicationService
from backend.modules.normalization.normalizer import normalize_adapter_item


class IngestedJobResult(BaseModel):
    """Result of normalizing, deduplicating, and pre-filtering a captured RawRecord."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    job: Job
    created: bool
    merged: bool
    lifecycle_status: JobLifecycleStatus
    prefilter_passed: bool | None = None


class IngestionPipeline:
    """Wires RawRecord capture into normalized Job rows (PREFILTERED or REJECTED)."""

    @staticmethod
    async def ingest_adapter_item(
        session: AsyncSession,
        *,
        source: Source,
        raw_record: RawRecord,
        item: AdapterItemDTO,
        actor_id: str = "ingestion_pipeline",
        correlation_id: str | None = None,
    ) -> IngestedJobResult:
        """Normalize AdapterItemDTO, upsert/merge Job, and run deterministic pre-filter."""
        normalized = normalize_adapter_item(
            item,
            source_id=source.id,
            raw_record_id=raw_record.id,
        )
        upsert_res = await DeduplicationService.upsert_or_merge_job(
            session,
            normalized,
            actor_id=actor_id,
            correlation_id=correlation_id,
        )

        prefilter_passed: bool | None = None
        if upsert_res.job.lifecycle_status == JobLifecycleStatus.DISCOVERED:
            eval_res = await EligibilityEvaluator.evaluate_job(
                session,
                upsert_res.job,
                raw_record_id=raw_record.id,
                actor_id=actor_id,
                correlation_id=correlation_id,
            )
            prefilter_passed = eval_res.passed

        return IngestedJobResult(
            job=upsert_res.job,
            created=upsert_res.created,
            merged=upsert_res.merged,
            lifecycle_status=upsert_res.job.lifecycle_status,
            prefilter_passed=prefilter_passed,
        )
