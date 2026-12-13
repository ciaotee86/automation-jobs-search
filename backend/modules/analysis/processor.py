"""Initial batch AI analysis processor with partial persistence and selective retry."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from backend.core.logging import get_logger
from backend.db.models.capability import Capability
from backend.db.models.enums import AnalysisKind, JobLifecycleStatus
from backend.db.models.job import Job, JobAnalysis
from backend.integrations.gemini.client import GeminiClient, GeminiRequest, GeminiResponse
from backend.integrations.gemini.prompt_guard import (
    build_isolated_system_instruction,
    wrap_untrusted_json_payload,
)
from backend.modules.analysis.batcher import DynamicBatcher
from backend.modules.analysis.schemas import (
    INPUT_SCHEMA_VERSION,
    OUTPUT_SCHEMA_VERSION,
    JobAnalysisInputEnvelope,
    JobAnalysisInputItem,
    JobAnalysisOutputEnvelope,
    JobAnalysisResultItem,
    compute_input_hash,
)
from backend.modules.audit.service import record_audit_event
from backend.modules.queueing.dlq import DlqService
from backend.modules.queueing.retry import RetryPolicy
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

INITIAL_BATCH_ANALYSIS_VERSION = "initial-batch.v1"
INITIAL_BATCH_PROMPT_VERSION = "initial-batch-prompt.v1"

_ANALYZABLE_STATUSES = frozenset(
    {
        JobLifecycleStatus.DISCOVERED,
        JobLifecycleStatus.PREFILTERED,
        JobLifecycleStatus.ANALYSIS_PENDING,
        JobLifecycleStatus.AI_FAILED,
    }
)

_INITIAL_BATCH_TASK_INSTRUCTION = """You are an IT freelance opportunity extraction engine.
Analyze each job inside the untrusted input payload and return a JSON object
matching schema_version "job-analysis-output.v1".

Rules:
1. Key every result strictly by the exact "job_id" UUID from the input job object.
   Return at most ONE result per input job_id.
2. NEVER invent facts, budgets, client names, emails, or hiring status
   absent from the input job or its evidence arrays.
3. If budget, duration, engagement_type, remote_status, or demand_type is not stated,
   return "unknown" (and null for numeric bounds).
4. Link skills, risks, and overall evidence_ids only to evidence IDs actually present
   in the input evidence objects when available.
5. Map requirements conservatively to the provided operator capability catalog.
6. Output valid JSON ONLY conforming to JobAnalysisOutputEnvelope."""


@dataclass(slots=True)
class BatchProcessResult:
    """Result of processing a single AI analysis batch with item-level isolation."""

    succeeded_ids: list[uuid.UUID]
    failed_items_for_retry: list[JobAnalysisInputItem]
    unknown_ids: list[str]
    errors_by_job_id: dict[uuid.UUID, list[str]] = field(default_factory=dict)
    duplicate_ids: list[uuid.UUID] = field(default_factory=list)
    provider_request_id: str | None = None
    latency_ms: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(slots=True)
class BatchExecutionSummary:
    """Aggregated outcome across dynamic batches and selective retries."""

    succeeded_ids: list[uuid.UUID] = field(default_factory=list)
    ai_failed_ids: list[uuid.UUID] = field(default_factory=list)
    dlq_item_ids: list[uuid.UUID] = field(default_factory=list)
    unknown_ids: list[str] = field(default_factory=list)
    attempts_used: int = 0
    errors_by_job_id: dict[uuid.UUID, list[str]] = field(default_factory=dict)


def _format_capability_catalog(capabilities: Sequence[Capability] | None) -> str:
    if not capabilities:
        return "OPERATOR_CAPABILITY_CATALOG: []"
    rows = [
        {
            "capability_id": str(cap.id),
            "service_group": cap.service_group,
            "capability_name": cap.capability_name,
            "level": cap.level.value if hasattr(cap.level, "value") else str(cap.level),
            "limitations": cap.limitations,
            "version": cap.version,
        }
        for cap in capabilities
        if getattr(cap, "active", True)
    ]
    return "OPERATOR_CAPABILITY_CATALOG:\n" + json.dumps(rows, ensure_ascii=False)


class BatchAnalysisProcessor:
    """Processes job batches via Gemini with partial persistence and selective retries."""

    def __init__(
        self,
        gemini_client: GeminiClient,
        *,
        batcher: DynamicBatcher | None = None,
        prompt_version: str = INITIAL_BATCH_PROMPT_VERSION,
        analysis_version: str = INITIAL_BATCH_ANALYSIS_VERSION,
        timeout_seconds: float = 60.0,
    ) -> None:
        self._client = gemini_client
        self.batcher = batcher or DynamicBatcher()
        self.prompt_version = prompt_version
        self.analysis_version = analysis_version
        self.timeout_seconds = timeout_seconds

    def build_request(
        self,
        jobs: Sequence[JobAnalysisInputItem],
        *,
        capabilities: Sequence[Capability] | None = None,
    ) -> GeminiRequest:
        """Build an isolated structured Gemini request for a validated <=30 job batch."""
        envelope = JobAnalysisInputEnvelope(
            schema_version=INPUT_SCHEMA_VERSION,
            jobs=list(jobs),
        )
        system_instruction = build_isolated_system_instruction(
            f"{_INITIAL_BATCH_TASK_INSTRUCTION}\n\n"
            f"Prompt version: {self.prompt_version}\n"
            f"{_format_capability_catalog(capabilities)}"
        )
        untrusted_payload = wrap_untrusted_json_payload(
            "job_analysis_batch",
            envelope.model_dump(mode="json"),
        )
        user_content = (
            "Extract structured job analysis records for every job inside the untrusted payload. "
            "Return JSON matching schema_version 'job-analysis-output.v1'.\n\n"
            f"{untrusted_payload}"
        )
        return GeminiRequest(
            system_instruction=system_instruction,
            user_content=user_content,
            response_schema=JobAnalysisOutputEnvelope,
            response_mime_type="application/json",
            temperature=0.0,
            timeout_seconds=self.timeout_seconds,
        )

    def _extract_raw_results(
        self, response: GeminiResponse
    ) -> tuple[list[Any] | None, str | None]:
        """Parse top-level envelope metadata without letting one bad item discard siblings."""
        payload = response.parsed_json
        if payload is None and response.text.strip():
            try:
                payload = json.loads(response.text)
            except Exception as exc:
                return None, f"Malformed JSON response: {exc}"

        if not isinstance(payload, dict):
            return None, "AI response payload must be a JSON object."

        schema_ver = payload.get("schema_version")
        if schema_ver != OUTPUT_SCHEMA_VERSION:
            return None, (
                f"Unexpected schema_version {schema_ver!r}; "
                f"expected {OUTPUT_SCHEMA_VERSION!r}."
            )

        results = payload.get("results")
        if not isinstance(results, list):
            return None, "AI response 'results' field must be a JSON array."

        return results, None

    async def process_batch_once(
        self,
        session: AsyncSession,
        jobs: Sequence[JobAnalysisInputItem],
        *,
        capabilities: Sequence[Capability] | None = None,
        retry_count: int = 0,
    ) -> BatchProcessResult:
        """Process one batch call, persist valid items, and return failures for retry."""
        if not jobs:
            return BatchProcessResult(
                succeeded_ids=[],
                failed_items_for_retry=[],
                unknown_ids=[],
            )

        expected_by_id: dict[uuid.UUID, JobAnalysisInputItem] = {
            item.job_id: item for item in jobs
        }
        if len(expected_by_id) != len(jobs):
            raise ValueError("Duplicate job_id values passed to process_batch_once.")

        request = self.build_request(jobs, capabilities=capabilities)
        try:
            response = await self._client.generate_structured(request)
        except Exception as exc:
            err_msg = f"AI provider error: {exc}"
            logger.warning(
                "AI batch request failed",
                extra={"batch_size": len(jobs), "retry_count": retry_count, "error": err_msg},
            )
            return BatchProcessResult(
                succeeded_ids=[],
                failed_items_for_retry=list(jobs),
                unknown_ids=[],
                errors_by_job_id={item.job_id: [err_msg] for item in jobs},
            )

        raw_results, envelope_error = self._extract_raw_results(response)
        if envelope_error is not None or raw_results is None:
            err_msg = envelope_error or "Invalid AI response envelope."
            logger.warning(
                "AI batch response envelope invalid",
                extra={"batch_size": len(jobs), "retry_count": retry_count, "error": err_msg},
            )
            return BatchProcessResult(
                succeeded_ids=[],
                failed_items_for_retry=list(jobs),
                unknown_ids=[],
                errors_by_job_id={item.job_id: [err_msg] for item in jobs},
                provider_request_id=response.provider_request_id,
                latency_ms=response.latency_ms,
                input_tokens=response.token_usage.input_tokens,
                output_tokens=response.token_usage.output_tokens,
            )

        # First pass: key strictly by job_id, detect unknown IDs and duplicate IDs.
        parsed_ids_in_order: list[tuple[uuid.UUID | None, str | None, Any]] = []
        id_counts: Counter[uuid.UUID] = Counter()
        unknown_ids: list[str] = []

        for raw_item in raw_results:
            if not isinstance(raw_item, dict):
                continue
            raw_job_id = raw_item.get("job_id")
            if raw_job_id is None:
                continue
            try:
                parsed_uuid = uuid.UUID(str(raw_job_id))
            except (ValueError, TypeError):
                unknown_ids.append(str(raw_job_id))
                continue

            if parsed_uuid not in expected_by_id:
                unknown_ids.append(str(parsed_uuid))
                continue

            id_counts[parsed_uuid] += 1
            parsed_ids_in_order.append((parsed_uuid, str(raw_job_id), raw_item))

        duplicate_ids = sorted(
            [jid for jid, count in id_counts.items() if count > 1],
            key=str,
        )
        duplicate_set = set(duplicate_ids)

        errors_by_job_id: dict[uuid.UUID, list[str]] = {}
        for dup_id in duplicate_ids:
            errors_by_job_id[dup_id] = [
                f"Duplicate job_id {dup_id} returned in batch response."
            ]

        succeeded_ids: list[uuid.UUID] = []
        validated_by_id: dict[uuid.UUID, JobAnalysisResultItem] = {}

        # Second pass: validate each non-duplicate expected item independently.
        for parsed_uuid, _, raw_item in parsed_ids_in_order:
            if parsed_uuid is None or parsed_uuid in duplicate_set:
                continue
            try:
                validated = JobAnalysisResultItem.model_validate(raw_item)
            except ValidationError as exc:
                errors_by_job_id[parsed_uuid] = [
                    f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}"
                    for err in exc.errors()
                ]
                continue

            validated_by_id[parsed_uuid] = validated

        # Persist all valid items immediately (partial persistence).
        for job_id, validated in validated_by_id.items():
            input_item = expected_by_id[job_id]
            analysis = JobAnalysis(
                job_id=job_id,
                analysis_kind=AnalysisKind.INITIAL_BATCH,
                analysis_version=self.analysis_version,
                provider=response.provider,
                model=response.model,
                prompt_version=self.prompt_version,
                schema_version=OUTPUT_SCHEMA_VERSION,
                input_hash=compute_input_hash(input_item, prompt_version=self.prompt_version),
                provider_request_id=response.provider_request_id,
                latency_ms=response.latency_ms,
                input_tokens=response.token_usage.input_tokens,
                output_tokens=response.token_usage.output_tokens,
                retry_count=max(0, retry_count),
                validation_errors_json=None,
                result_json=validated.model_dump(mode="json"),
                confidence=Decimal(f"{validated.confidence:.3f}"),
                status="COMPLETED",
            )
            session.add(analysis)

            job_row = await session.get(Job, job_id)
            if job_row is not None and job_row.lifecycle_status in _ANALYZABLE_STATUSES:
                job_row.lifecycle_status = JobLifecycleStatus.ANALYZED

            succeeded_ids.append(job_id)

        if succeeded_ids:
            await session.flush()

        # Collect missing, duplicate, and invalid items for selective retry.
        failed_items_for_retry: list[JobAnalysisInputItem] = []
        for item in jobs:
            if item.job_id in validated_by_id:
                continue
            if item.job_id not in errors_by_job_id:
                errors_by_job_id[item.job_id] = [
                    f"Missing result for job_id {item.job_id} in AI batch response."
                ]
            failed_items_for_retry.append(item)

        if unknown_ids or duplicate_ids or failed_items_for_retry:
            logger.info(
                "Batch analysis partial result",
                extra={
                    "succeeded_count": len(succeeded_ids),
                    "retry_count_pending": len(failed_items_for_retry),
                    "unknown_count": len(unknown_ids),
                    "duplicate_count": len(duplicate_ids),
                },
            )

        return BatchProcessResult(
            succeeded_ids=succeeded_ids,
            failed_items_for_retry=failed_items_for_retry,
            unknown_ids=unknown_ids,
            errors_by_job_id=errors_by_job_id,
            duplicate_ids=duplicate_ids,
            provider_request_id=response.provider_request_id,
            latency_ms=response.latency_ms,
            input_tokens=response.token_usage.input_tokens,
            output_tokens=response.token_usage.output_tokens,
        )

    async def process_with_retries(
        self,
        session: AsyncSession,
        jobs: Sequence[JobAnalysisInputItem],
        *,
        capabilities: Sequence[Capability] | None = None,
        max_retries: int = 3,
        retry_policy: RetryPolicy | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
        commit: bool = False,
        correlation_id: str | None = None,
    ) -> BatchExecutionSummary:
        """Analyze jobs with dynamic batching, selective retries, and DLQ on exhaustion."""
        summary = BatchExecutionSummary()
        if not jobs:
            return summary

        policy = retry_policy or RetryPolicy(max_attempts=max(1, max_retries))
        sleeper = sleep_fn or asyncio.sleep

        pending_items = list(jobs)
        attempt = 0

        while pending_items:
            summary.attempts_used = attempt + 1
            next_round_failures: list[JobAnalysisInputItem] = []

            for sub_batch in self.batcher.create_batches(pending_items):
                result = await self.process_batch_once(
                    session,
                    sub_batch,
                    capabilities=capabilities,
                    retry_count=attempt,
                )
                summary.succeeded_ids.extend(result.succeeded_ids)
                summary.unknown_ids.extend(result.unknown_ids)
                for jid, errs in result.errors_by_job_id.items():
                    summary.errors_by_job_id[jid] = errs
                next_round_failures.extend(result.failed_items_for_retry)

            pending_items = next_round_failures
            if not pending_items:
                break

            attempt += 1
            if attempt > max_retries:
                break

            delay = policy.next_delay(attempt)
            if delay > 0:
                await sleeper(delay)

        # Retry exhaustion: mark AI_FAILED and enqueue DlqItem (NEVER convert to REJECT).
        for failed_item in pending_items:
            errs = summary.errors_by_job_id.get(
                failed_item.job_id,
                ["AI analysis failed after retry exhaustion."],
            )
            error_message = "; ".join(errs)[:2000]
            job_row = await session.get(Job, failed_item.job_id)
            if job_row is not None:
                prev_status = (
                    job_row.lifecycle_status.value
                    if hasattr(job_row.lifecycle_status, "value")
                    else str(job_row.lifecycle_status)
                )
                job_row.lifecycle_status = JobLifecycleStatus.AI_FAILED
                await record_audit_event(
                    session,
                    actor_type="SYSTEM",
                    actor_id="ai_batch_processor",
                    action="JOB_AI_FAILED",
                    entity_type="job",
                    entity_id=str(failed_item.job_id),
                    before_json={"lifecycle_status": prev_status},
                    after_json={"lifecycle_status": JobLifecycleStatus.AI_FAILED.value},
                    reason=error_message,
                    correlation_id=correlation_id,
                )

            dlq_item = await DlqService.enqueue_item(
                session,
                queue_name="ai_analysis",
                task_name="ai_initial_batch_analysis",
                entity_type="job",
                entity_id=str(failed_item.job_id),
                idempotency_key=(
                    f"ai_initial_batch:{failed_item.job_id}:"
                    f"{compute_input_hash(failed_item, prompt_version=self.prompt_version)}"
                ),
                payload={
                    "job_id": str(failed_item.job_id),
                    "source_id": str(failed_item.source_id),
                    "prompt_version": self.prompt_version,
                    "schema_version": OUTPUT_SCHEMA_VERSION,
                    "errors": errs,
                },
                error_code="AI_ANALYSIS_RETRY_EXHAUSTED",
                error_message=error_message,
                retry_count=max_retries,
                correlation_id=correlation_id,
            )
            summary.ai_failed_ids.append(failed_item.job_id)
            summary.dlq_item_ids.append(dlq_item.id)

        await session.flush()
        if commit:
            await session.commit()

        return summary
