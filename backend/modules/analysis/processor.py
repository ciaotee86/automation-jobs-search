"""Initial batch AI analysis processor with partial persistence and selective retry."""

from __future__ import annotations

import asyncio
import json
import math
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from backend.core.logging import get_logger
from backend.db.models.capability import Capability
from backend.db.models.enums import (
    AnalysisKind,
    BudgetStatus,
    DeliveryMode,
    DemandType,
    DurationBucket,
    EligibilityStatus,
    EmploymentTerm,
    EngagementModel,
    JobLifecycleStatus,
    ScopeType,
)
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
    OUTPUT_SCHEMA_VERSION_V2,
    JobAnalysisInputEnvelope,
    JobAnalysisInputItem,
    JobAnalysisOutputEnvelope,
    JobAnalysisOutputEnvelopeV2,
    JobAnalysisResultItem,
    JobAnalysisResultItemV2,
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
INITIAL_BATCH_ANALYSIS_VERSION_V2 = "initial-batch.v2"
INITIAL_BATCH_PROMPT_VERSION_V2 = "initial-batch-prompt.v2"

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

_INITIAL_BATCH_TASK_INSTRUCTION_V2 = """You are an IT freelance opportunity extraction and taxonomy engine.
Analyze each job inside the untrusted input payload and return a JSON object
matching schema_version "job-analysis-output.v2".

Independent 6-Dimension Classification Rules:
1. Classify these 6 independent dimensions separately:
   - engagement_model: "freelance_project" | "freelance_contract" | "employee" | "unknown"
   - employment_term: "one_off" | "short_term" | "ongoing" | "permanent" | "unknown"
   - delivery_mode: "remote" | "onsite" | "hybrid" | "unknown"
   - scope_type: "defined_deliverables" | "ongoing_responsibilities" | "mixed" | "unknown"
   - duration_bucket: "micro_1_5_days" | "short_1_8_weeks" | "over_8_weeks" | "unknown"
   - demand_type: "active" | "potential" | "unknown"
2. NEVER infer "freelance_project" or "freelance_contract" from the word "remote".
   "remote" ONLY describes delivery_mode; employee roles can also be remote.
3. NEVER infer a short duration ("micro_1_5_days" or "short_1_8_weeks") from a vague
   or unstated timeline. When duration is not explicitly bounded, return
   duration_bucket="unknown" and null for duration.min_days and duration.max_days.
4. Distinguish contextual negations carefully:
   - Negated employment phrases (e.g., "not a full-time role", "no permanent employment",
     "not a W-2 position") are NOT employment_evidence.
   - Negated onsite/travel phrases (e.g., "no onsite required", "no travel") are NOT
     onsite_travel_evidence.
5. NEVER invent location, budget, client names, emails/contacts, or hiring status
   absent from the input job or its evidence arrays. Return "unknown" and null bounds
   (min/max/currency) when missing.
6. Quote short verbatim spans from the input text in:
   - freelance_evidence, employment_evidence, onsite_travel_evidence, location_evidence,
     deliverables, and ongoing_responsibilities.
7. Key every result strictly by the exact "job_id" UUID from the input job object.
   Return at most ONE result per input job_id.
8. Link skills, risks, and overall evidence_ids only to evidence IDs actually present
   in the input evidence objects when available.
9. Map requirements conservatively to the provided operator capability catalog, explain
   the classification briefly in classification_reason, and list missing facts in
   missing_information.
10. Output valid JSON ONLY conforming to JobAnalysisOutputEnvelopeV2."""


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
        prompt_version: str | None = None,
        analysis_version: str | None = None,
        schema_version: Literal["v1", "v2"] = "v1",
        use_v2: bool | None = None,
        timeout_seconds: float = 60.0,
    ) -> None:
        if schema_version not in ("v1", "v2"):
            raise ValueError(f"Unsupported schema_version: {schema_version!r}")
        if use_v2 is not None:
            if use_v2 and schema_version == "v1":
                effective_schema: Literal["v1", "v2"] = "v2"
            elif not use_v2 and schema_version == "v2":
                raise ValueError("Conflicting schema_version='v2' and use_v2=False.")
            else:
                effective_schema = schema_version
        else:
            effective_schema = schema_version

        self._client = gemini_client
        self.schema_version: Literal["v1", "v2"] = effective_schema
        self.use_v2: bool = effective_schema == "v2"
        self._output_schema_version: str = (
            OUTPUT_SCHEMA_VERSION_V2 if self.use_v2 else OUTPUT_SCHEMA_VERSION
        )
        self.batcher = batcher or DynamicBatcher.for_schema_version(self.schema_version)
        self.prompt_version = (
            prompt_version
            if prompt_version is not None
            else (
                INITIAL_BATCH_PROMPT_VERSION_V2
                if self.use_v2
                else INITIAL_BATCH_PROMPT_VERSION
            )
        )
        self.analysis_version = (
            analysis_version
            if analysis_version is not None
            else (
                INITIAL_BATCH_ANALYSIS_VERSION_V2
                if self.use_v2
                else INITIAL_BATCH_ANALYSIS_VERSION
            )
        )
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
        task_instruction = (
            _INITIAL_BATCH_TASK_INSTRUCTION_V2
            if self.use_v2
            else _INITIAL_BATCH_TASK_INSTRUCTION
        )
        system_instruction = build_isolated_system_instruction(
            f"{task_instruction}\n\n"
            f"Prompt version: {self.prompt_version}\n"
            f"{_format_capability_catalog(capabilities)}"
        )
        untrusted_payload = wrap_untrusted_json_payload(
            "job_analysis_batch",
            envelope.model_dump(mode="json"),
        )
        user_content = (
            "Extract structured job analysis records for every job inside the untrusted payload. "
            f"Return JSON matching schema_version '{self._output_schema_version}'.\n\n"
            f"{untrusted_payload}"
        )
        response_schema = (
            JobAnalysisOutputEnvelopeV2 if self.use_v2 else JobAnalysisOutputEnvelope
        )
        return GeminiRequest(
            system_instruction=system_instruction,
            user_content=user_content,
            response_schema=response_schema,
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
        if schema_ver != self._output_schema_version:
            return None, (
                f"Unexpected schema_version {schema_ver!r}; "
                f"expected {self._output_schema_version!r}."
            )

        results = payload.get("results")
        if not isinstance(results, list):
            return None, "AI response 'results' field must be a JSON array."

        return results, None

    @staticmethod
    def _apply_v2_job_fields(job_row: Job, validated: JobAnalysisResultItemV2) -> None:
        """Populate Job v2 taxonomy columns safely without clobbering known v1 facts."""
        job_row.engagement_model = EngagementModel(validated.engagement_model.upper())
        job_row.employment_term = EmploymentTerm(validated.employment_term.upper())
        job_row.delivery_mode = DeliveryMode(validated.delivery_mode.upper())
        job_row.scope_type = ScopeType(validated.scope_type.upper())
        job_row.duration_bucket = DurationBucket(validated.duration_bucket.upper())
        job_row.classification_confidence = Decimal(f"{validated.confidence:.3f}")
        reason = validated.classification_reason.strip()
        job_row.classification_reason = reason or None

        if job_row.demand_type == DemandType.UNKNOWN:
            mapped_demand = DemandType(validated.demand_type.upper())
            if mapped_demand in (DemandType.ACTIVE, DemandType.POTENTIAL):
                job_row.demand_type = mapped_demand

        if job_row.budget_status == BudgetStatus.UNKNOWN:
            if validated.budget.status == "not_applicable":
                job_row.budget_status = BudgetStatus.NOT_APPLICABLE
            elif validated.budget.status == "known":
                job_row.budget_status = BudgetStatus.KNOWN
                if job_row.budget_min is None and job_row.budget_max is None:
                    if validated.budget.min is not None:
                        job_row.budget_min = Decimal(f"{validated.budget.min:.2f}")
                    if validated.budget.max is not None:
                        job_row.budget_max = Decimal(f"{validated.budget.max:.2f}")
                if job_row.budget_currency is None and validated.budget.currency:
                    currency_code = validated.budget.currency.strip().upper()[:3]
                    if currency_code:
                        job_row.budget_currency = currency_code

        if job_row.duration_min_days is None and job_row.duration_max_days is None:
            if validated.duration.min_days is not None:
                job_row.duration_min_days = validated.duration.min_days
            if validated.duration.max_days is not None:
                job_row.duration_max_days = validated.duration.max_days

        reject_codes: list[str] = []
        if job_row.engagement_model == EngagementModel.EMPLOYEE:
            reject_codes.append("AI_ENGAGEMENT_EMPLOYEE")
        if job_row.employment_term in {EmploymentTerm.ONGOING, EmploymentTerm.PERMANENT}:
            reject_codes.append(f"AI_TERM_{job_row.employment_term.value}")
        if job_row.scope_type == ScopeType.ONGOING_RESPONSIBILITIES:
            reject_codes.append("AI_ONGOING_RESPONSIBILITIES")
        if job_row.duration_bucket == DurationBucket.OVER_8_WEEKS:
            reject_codes.append("DURATION_OVER_8_WEEKS")
        if job_row.delivery_mode == DeliveryMode.ONSITE:
            reject_codes.append("ONSITE_REQUIRED")
        elif job_row.delivery_mode == DeliveryMode.HYBRID:
            reject_codes.append("HYBRID_REQUIRED")

        if reject_codes:
            job_row.eligibility_status = EligibilityStatus.REJECT
            job_row.eligibility_reason_codes_json = reject_codes
        elif (
            job_row.engagement_model
            in {EngagementModel.FREELANCE_PROJECT, EngagementModel.FREELANCE_CONTRACT}
            and job_row.delivery_mode == DeliveryMode.REMOTE
            and job_row.scope_type == ScopeType.DEFINED_DELIVERABLES
            and job_row.duration_bucket
            in {DurationBucket.MICRO_1_5_DAYS, DurationBucket.SHORT_1_8_WEEKS}
        ):
            job_row.eligibility_status = EligibilityStatus.ELIGIBLE
            job_row.eligibility_reason_codes_json = []
        else:
            review_codes: list[str] = []
            if job_row.engagement_model == EngagementModel.UNKNOWN:
                review_codes.append("UNKNOWN_ENGAGEMENT_MODEL")
            if job_row.duration_bucket == DurationBucket.UNKNOWN:
                review_codes.append("UNKNOWN_DURATION")
            if job_row.scope_type in {ScopeType.UNKNOWN, ScopeType.MIXED}:
                review_codes.append("UNCLEAR_SCOPE_TYPE")
            if job_row.delivery_mode == DeliveryMode.UNKNOWN:
                review_codes.append("UNKNOWN_DELIVERY_MODE")
            job_row.eligibility_status = EligibilityStatus.REVIEW
            job_row.eligibility_reason_codes_json = review_codes

    async def process_batch_once(
        self,
        session: AsyncSession,
        jobs: Sequence[JobAnalysisInputItem],
        *,
        capabilities: Sequence[Capability] | None = None,
        retry_count: int = 0,
        shadow_mode: bool = False,
        update_job_fields: bool = True,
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
        validated_by_id: dict[uuid.UUID, JobAnalysisResultItem | JobAnalysisResultItemV2] = {}
        item_model = JobAnalysisResultItemV2 if self.use_v2 else JobAnalysisResultItem

        # Second pass: validate each non-duplicate expected item independently.
        for parsed_uuid, _, raw_item in parsed_ids_in_order:
            if parsed_uuid is None or parsed_uuid in duplicate_set:
                continue
            try:
                validated = item_model.model_validate(raw_item)
            except ValidationError as exc:
                errors_by_job_id[parsed_uuid] = [
                    f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}"
                    for err in exc.errors()
                ]
                continue

            validated_by_id[parsed_uuid] = validated

        # Persist all valid items immediately (partial persistence).
        analysis_status = "SHADOW" if shadow_mode else "COMPLETED"
        for job_id, validated in validated_by_id.items():
            input_item = expected_by_id[job_id]
            analysis = JobAnalysis(
                job_id=job_id,
                analysis_kind=AnalysisKind.INITIAL_BATCH,
                analysis_version=self.analysis_version,
                provider=response.provider,
                model=response.model,
                prompt_version=self.prompt_version,
                schema_version=self._output_schema_version,
                input_hash=compute_input_hash(input_item, prompt_version=self.prompt_version),
                provider_request_id=response.provider_request_id,
                latency_ms=response.latency_ms,
                input_tokens=response.token_usage.input_tokens,
                output_tokens=response.token_usage.output_tokens,
                retry_count=max(0, retry_count),
                validation_errors_json=None,
                result_json=validated.model_dump(mode="json"),
                confidence=Decimal(f"{validated.confidence:.3f}"),
                status=analysis_status,
            )
            session.add(analysis)

            if not shadow_mode:
                job_row = await session.get(Job, job_id)
                if job_row is not None:
                    if job_row.lifecycle_status in _ANALYZABLE_STATUSES:
                        job_row.lifecycle_status = JobLifecycleStatus.ANALYZED
                    if update_job_fields and isinstance(validated, JobAnalysisResultItemV2):
                        self._apply_v2_job_fields(job_row, validated)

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
        shadow_mode: bool = False,
        update_job_fields: bool = True,
    ) -> BatchExecutionSummary:
        """Analyze jobs with dynamic batching, selective retries, and DLQ on exhaustion."""
        summary = BatchExecutionSummary()
        if not jobs:
            return summary

        policy = retry_policy or RetryPolicy(max_attempts=max(1, max_retries))
        sleeper = sleep_fn or asyncio.sleep
        extra_context_tokens = (
            math.ceil(len(_format_capability_catalog(capabilities)) / self.batcher.chars_per_token)
            if capabilities
            else 0
        )

        pending_items = list(jobs)
        attempt = 0

        while pending_items:
            summary.attempts_used = attempt + 1
            next_round_failures: list[JobAnalysisInputItem] = []

            for sub_batch in self.batcher.create_batches(
                pending_items,
                extra_context_tokens=extra_context_tokens,
            ):
                result = await self.process_batch_once(
                    session,
                    sub_batch,
                    capabilities=capabilities,
                    retry_count=attempt,
                    shadow_mode=shadow_mode,
                    update_job_fields=update_job_fields,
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

        # Retry exhaustion: mark AI_FAILED (unless shadow_mode) and enqueue DlqItem (NEVER convert to REJECT).
        for failed_item in pending_items:
            errs = summary.errors_by_job_id.get(
                failed_item.job_id,
                ["AI analysis failed after retry exhaustion."],
            )
            error_message = "; ".join(errs)[:2000]
            if not shadow_mode:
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

            mode_suffix = ":shadow" if shadow_mode else ""
            dlq_item = await DlqService.enqueue_item(
                session,
                queue_name="ai_analysis",
                task_name="ai_initial_batch_analysis",
                entity_type="job",
                entity_id=str(failed_item.job_id),
                idempotency_key=(
                    f"ai_initial_batch:{failed_item.job_id}:"
                    f"{compute_input_hash(failed_item, prompt_version=self.prompt_version)}"
                    f"{mode_suffix}"
                ),
                payload={
                    "job_id": str(failed_item.job_id),
                    "source_id": str(failed_item.source_id),
                    "prompt_version": self.prompt_version,
                    "schema_version": self._output_schema_version,
                    "shadow_mode": shadow_mode,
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
