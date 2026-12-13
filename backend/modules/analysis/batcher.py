"""Dynamic token-aware batcher capping AI analysis requests at <= 30 jobs."""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import dataclass

from backend.core.errors import ValidationFailedError
from backend.modules.analysis.schemas import MAX_BATCH_JOBS, JobAnalysisInputItem


@dataclass(frozen=True, slots=True)
class PlannedBatch:
    """A single dynamically sized batch with token budget estimates."""

    jobs: list[JobAnalysisInputItem]
    estimated_input_tokens: int
    estimated_output_tokens: int


class DynamicBatcher:
    """Hybrid batcher enforcing <= 30 jobs/request and conservative token-budget scaling."""

    def __init__(
        self,
        *,
        max_jobs: int = MAX_BATCH_JOBS,
        max_input_tokens: int = 24_000,
        max_output_tokens: int = 16_000,
        system_overhead_tokens: int = 2_000,
        safety_margin_tokens: int = 2_000,
        estimated_output_tokens_per_job: int = 450,
        per_job_overhead_tokens: int = 60,
        chars_per_token: float = 3.5,
    ) -> None:
        if max_jobs < 1 or max_jobs > MAX_BATCH_JOBS:
            raise ValueError(f"max_jobs must be between 1 and {MAX_BATCH_JOBS}, got {max_jobs}.")
        if max_input_tokens <= 0 or max_output_tokens <= 0:
            raise ValueError("Token budgets must be positive.")
        if chars_per_token <= 0:
            raise ValueError("chars_per_token must be positive.")

        self.max_jobs = max_jobs
        self.max_input_tokens = max_input_tokens
        self.max_output_tokens = max_output_tokens
        self.system_overhead_tokens = max(0, system_overhead_tokens)
        self.safety_margin_tokens = max(0, safety_margin_tokens)
        self.estimated_output_tokens_per_job = max(1, estimated_output_tokens_per_job)
        self.per_job_overhead_tokens = max(0, per_job_overhead_tokens)
        self.chars_per_token = float(chars_per_token)

    @property
    def effective_input_budget(self) -> int:
        """Available input token budget after reserving system prompt and safety margin."""
        reserved = self.system_overhead_tokens + self.safety_margin_tokens
        return max(500, self.max_input_tokens - reserved)

    def estimate_job_tokens(self, job: JobAnalysisInputItem) -> int:
        """Conservatively estimate input tokens for a single job payload."""
        serialized = json.dumps(
            job.model_dump(mode="json"),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        base_tokens = math.ceil(len(serialized) / self.chars_per_token)
        evidence_count = (
            len(job.country_evidence)
            + len(job.remote_evidence)
            + len(job.contract_evidence)
            + len(job.budget_evidence)
            + len(job.freshness_evidence)
        )
        return base_tokens + self.per_job_overhead_tokens + (evidence_count * 12)

    def plan_batches(
        self,
        jobs: Sequence[JobAnalysisInputItem],
        *,
        extra_context_tokens: int = 0,
    ) -> list[PlannedBatch]:
        """Partition jobs into batches bounded by <= max_jobs and token budgets."""
        if not jobs:
            return []

        seen_ids: set[str] = set()
        for item in jobs:
            key = str(item.job_id)
            if key in seen_ids:
                raise ValidationFailedError(
                    f"Duplicate job_id {key} in batcher input.",
                    details={"job_id": key},
                )
            seen_ids.add(key)

        available_input_budget = max(
            500, self.effective_input_budget - max(0, extra_context_tokens)
        )
        batches: list[PlannedBatch] = []

        current_jobs: list[JobAnalysisInputItem] = []
        current_input_tokens = 0
        current_output_tokens = 0

        for job in jobs:
            job_input_tokens = self.estimate_job_tokens(job)
            job_output_tokens = self.estimated_output_tokens_per_job

            exceeds_count = len(current_jobs) >= self.max_jobs
            exceeds_input = (
                bool(current_jobs)
                and (current_input_tokens + job_input_tokens) > available_input_budget
            )
            exceeds_output = (
                bool(current_jobs)
                and (current_output_tokens + job_output_tokens) > self.max_output_tokens
            )

            if exceeds_count or exceeds_input or exceeds_output:
                batches.append(
                    PlannedBatch(
                        jobs=current_jobs,
                        estimated_input_tokens=current_input_tokens,
                        estimated_output_tokens=current_output_tokens,
                    )
                )
                current_jobs = []
                current_input_tokens = 0
                current_output_tokens = 0

            current_jobs.append(job)
            current_input_tokens += job_input_tokens
            current_output_tokens += job_output_tokens

        if current_jobs:
            batches.append(
                PlannedBatch(
                    jobs=current_jobs,
                    estimated_input_tokens=current_input_tokens,
                    estimated_output_tokens=current_output_tokens,
                )
            )

        return batches

    def create_batches(
        self,
        jobs: Sequence[JobAnalysisInputItem],
        *,
        extra_context_tokens: int = 0,
    ) -> list[list[JobAnalysisInputItem]]:
        """Return batches as plain lists of JobAnalysisInputItem."""
        return [
            planned.jobs
            for planned in self.plan_batches(jobs, extra_context_tokens=extra_context_tokens)
        ]
