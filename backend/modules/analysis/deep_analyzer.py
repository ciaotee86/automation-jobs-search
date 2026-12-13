"""Quota-gated deep analysis generator producing non-committal proposal outlines."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from backend.core.errors import ValidationFailedError
from backend.core.logging import get_logger
from backend.db.models.capability import Capability
from backend.db.models.enums import AnalysisKind, JobLifecycleStatus
from backend.db.models.job import Job, JobAnalysis, JobEvidence
from backend.integrations.gemini.client import GeminiClient, GeminiRequest
from backend.integrations.gemini.prompt_guard import (
    build_isolated_system_instruction,
    wrap_untrusted_json_payload,
)
from backend.modules.audit.service import record_audit_event
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

DEEP_ANALYSIS_VERSION = "deep-analysis.v1"
DEEP_ANALYSIS_PROMPT_VERSION = "deep-analysis-prompt.v1"
DEEP_ANALYSIS_SCHEMA_VERSION: Literal["deep-analysis-output.v1"] = "deep-analysis-output.v1"

RecommendedActionLiteral = Literal["pursue", "review", "reject"]

_DEEP_ELIGIBLE_STATUSES = frozenset(
    {
        JobLifecycleStatus.ANALYZED,
        JobLifecycleStatus.QUALIFIED,
        JobLifecycleStatus.DEEP_ANALYSIS_PENDING,
    }
)

_COMMITMENT_VIOLATION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"(?:\$|€|£)\s*\d[\d,]*(?:\.\d+)?|"
            r"\b\d[\d,]*(?:\.\d+)?\s*(?:USD|EUR|GBP|VND|dollars?)\b",
            re.IGNORECASE,
        ),
        "pricing or currency figure",
    ),
    (
        re.compile(
            r"\b(?:fixed[\s-]+price|fixed[\s-]+fee|guaranteed\s+delivery|"
            r"binding\s+milestone|we\s+guarantee|commit\s+to\s+deliver\s+(?:in|by))\b",
            re.IGNORECASE,
        ),
        "binding delivery or milestone commitment",
    ),
)

_DEEP_ANALYSIS_TASK_INSTRUCTION = """You are a senior technical delivery architect performing
Deep Analysis on a qualified IT freelance opportunity.
Analyze the untrusted job details and evidence against the operator's verified capability matrix
and initial extraction.

Return JSON matching schema_version "deep-analysis-output.v1" with:
- deliverables_summary: concise grounded summary of requested deliverables
- implementation_scope: realistic technical scope and architectural boundaries
- skill_gaps: list of missing or partial skills compared to the capability matrix
- delivery_risks: list of concrete technical, scope, or compliance risks
- clarification_questions: list of high-signal questions to ask the client before quoting
- recommended_action: one of "pursue", "review", or "reject"
- proposal_outline: a NON-COMMITTAL technical approach outline ONLY.
  STRICT PROHIBITION: Do NOT include pricing, hourly/fixed rates, currency figures,
  binding deadlines, or milestone promises in proposal_outline.
- confidence: float in [0.0, 1.0]
- evidence_ids: list of supporting evidence IDs from the provided input."""


def find_unapproved_commitment_violations(text: str) -> list[str]:
    """Detect forbidden pricing or binding milestone promises in generated outlines."""
    violations: list[str] = []
    for pattern, label in _COMMITMENT_VIOLATION_PATTERNS:
        if pattern.search(text or ""):
            violations.append(label)
    return violations


def _coerce_text_block(value: Any) -> Any:
    if isinstance(value, list):
        return "\n".join(f"- {str(item).strip()}" for item in value if str(item).strip())
    return value


class DeepAnalysisOutput(BaseModel):
    """Strictly validated Deep Analysis output with non-committal proposal outline guard."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["deep-analysis-output.v1"] = DEEP_ANALYSIS_SCHEMA_VERSION
    deliverables_summary: str = Field(min_length=1, max_length=4000)
    implementation_scope: str = Field(min_length=1, max_length=6000)
    skill_gaps: list[str] = Field(default_factory=list)
    delivery_risks: list[str] = Field(default_factory=list)
    clarification_questions: list[str] = Field(default_factory=list)
    recommended_action: RecommendedActionLiteral
    proposal_outline: str = Field(min_length=1, max_length=6000)
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    evidence_ids: list[str] = Field(default_factory=list)

    @field_validator(
        "deliverables_summary",
        "implementation_scope",
        "proposal_outline",
        mode="before",
    )
    @classmethod
    def _coerce_blocks(cls, value: Any) -> Any:
        return _coerce_text_block(value)

    @field_validator("recommended_action", mode="before")
    @classmethod
    def _normalize_action(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("proposal_outline")
    @classmethod
    def _enforce_non_committal_outline(cls, value: str) -> str:
        violations = find_unapproved_commitment_violations(value)
        if violations:
            raise ValueError(
                "proposal_outline must remain non-committal and must not include: "
                + ", ".join(violations)
            )
        return value


@dataclass(slots=True)
class DeepAnalysisResult:
    """Result container linking persisted JobAnalysis ORM record and validated schema."""

    analysis: JobAnalysis
    output: DeepAnalysisOutput
    provider_request_id: str | None = None


class DeepAnalyzer:
    """Generates and persists Deep Analysis records for Priority/Review jobs."""

    def __init__(
        self,
        gemini_client: GeminiClient,
        *,
        prompt_version: str = DEEP_ANALYSIS_PROMPT_VERSION,
        analysis_version: str = DEEP_ANALYSIS_VERSION,
        timeout_seconds: float = 60.0,
    ) -> None:
        self._client = gemini_client
        self.prompt_version = prompt_version
        self.analysis_version = analysis_version
        self.timeout_seconds = timeout_seconds

    def _build_input_payload(
        self,
        job: Job,
        *,
        evidences: Sequence[JobEvidence] | None = None,
        initial_analysis: JobAnalysis | None = None,
    ) -> dict[str, Any]:
        evidence_items = [
            {
                "evidence_id": str(ev.id),
                "evidence_type": ev.evidence_type,
                "field_name": ev.field_name,
                "quoted_text": ev.quoted_text,
                "source_url": ev.source_url,
            }
            for ev in (evidences or [])
        ]
        return {
            "job_id": str(job.id),
            "title": job.title,
            "description": job.description,
            "country_code": job.country_code,
            "remote_status": (
                job.remote_status.value
                if hasattr(job.remote_status, "value")
                else str(job.remote_status)
            ),
            "engagement_type": (
                job.engagement_type.value
                if hasattr(job.engagement_type, "value")
                else str(job.engagement_type)
            ),
            "budget_status": (
                job.budget_status.value
                if hasattr(job.budget_status, "value")
                else str(job.budget_status)
            ),
            "evidences": evidence_items,
            "initial_analysis": initial_analysis.result_json if initial_analysis else None,
        }

    def _compute_hash(
        self,
        payload: dict[str, Any],
        capabilities: Sequence[Capability] | None,
    ) -> str:
        cap_snapshot = [
            {
                "id": str(cap.id),
                "name": cap.capability_name,
                "level": cap.level.value if hasattr(cap.level, "value") else str(cap.level),
                "version": cap.version,
            }
            for cap in (capabilities or [])
            if getattr(cap, "active", True)
        ]
        encoded = json.dumps(
            {
                "schema_version": DEEP_ANALYSIS_SCHEMA_VERSION,
                "prompt_version": self.prompt_version,
                "payload": payload,
                "capabilities": cap_snapshot,
            },
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def build_request(
        self,
        job: Job,
        *,
        evidences: Sequence[JobEvidence] | None = None,
        capabilities: Sequence[Capability] | None = None,
        initial_analysis: JobAnalysis | None = None,
    ) -> tuple[GeminiRequest, str]:
        """Build an isolated Gemini request and deterministic input_hash for Deep Analysis."""
        payload = self._build_input_payload(
            job,
            evidences=evidences,
            initial_analysis=initial_analysis,
        )
        input_hash = self._compute_hash(payload, capabilities)

        cap_rows = [
            {
                "capability_id": str(cap.id),
                "service_group": cap.service_group,
                "capability_name": cap.capability_name,
                "level": cap.level.value if hasattr(cap.level, "value") else str(cap.level),
                "evidence_description": cap.evidence_description,
                "limitations": cap.limitations,
                "version": cap.version,
            }
            for cap in (capabilities or [])
            if getattr(cap, "active", True)
        ]

        system_instruction = build_isolated_system_instruction(
            f"{_DEEP_ANALYSIS_TASK_INSTRUCTION}\n\n"
            f"Prompt version: {self.prompt_version}\n"
            f"OPERATOR_CAPABILITY_MATRIX:\n{json.dumps(cap_rows, ensure_ascii=False)}"
        )
        untrusted_job_block = wrap_untrusted_json_payload("deep_analysis_job", payload)
        user_content = (
            "Produce a grounded Deep Analysis JSON response for the untrusted job data below. "
            "Keep proposal_outline strictly non-committal.\n\n"
            f"{untrusted_job_block}"
        )
        request = GeminiRequest(
            system_instruction=system_instruction,
            user_content=user_content,
            response_schema=DeepAnalysisOutput,
            response_mime_type="application/json",
            temperature=0.0,
            timeout_seconds=self.timeout_seconds,
        )
        return request, input_hash

    async def analyze_job(
        self,
        session: AsyncSession,
        job: Job,
        *,
        evidences: Sequence[JobEvidence] | None = None,
        capabilities: Sequence[Capability] | None = None,
        initial_analysis: JobAnalysis | None = None,
        correlation_id: str | None = None,
        commit: bool = False,
    ) -> DeepAnalysisResult:
        """Execute Deep Analysis for a job and persist JobAnalysis(DEEP_ANALYSIS)."""
        request, input_hash = self.build_request(
            job,
            evidences=evidences,
            capabilities=capabilities,
            initial_analysis=initial_analysis,
        )
        response = await self._client.generate_structured(request)

        raw_payload: Any = response.parsed_json
        if raw_payload is None and response.text.strip():
            try:
                raw_payload = json.loads(response.text)
            except Exception as exc:
                raise ValidationFailedError(
                    f"Deep analysis returned malformed JSON: {exc}",
                    code="DEEP_ANALYSIS_INVALID_JSON",
                ) from exc

        try:
            validated = DeepAnalysisOutput.model_validate(raw_payload)
        except Exception as exc:
            raise ValidationFailedError(
                f"Deep analysis output failed validation: {exc}",
                code="DEEP_ANALYSIS_VALIDATION_FAILED",
            ) from exc

        analysis = JobAnalysis(
            job_id=job.id,
            analysis_kind=AnalysisKind.DEEP_ANALYSIS,
            analysis_version=self.analysis_version,
            provider=response.provider,
            model=response.model,
            prompt_version=self.prompt_version,
            schema_version=DEEP_ANALYSIS_SCHEMA_VERSION,
            input_hash=input_hash,
            provider_request_id=response.provider_request_id,
            latency_ms=response.latency_ms,
            input_tokens=response.token_usage.input_tokens,
            output_tokens=response.token_usage.output_tokens,
            retry_count=0,
            validation_errors_json=None,
            result_json=validated.model_dump(mode="json"),
            confidence=Decimal(f"{validated.confidence:.3f}"),
            status="COMPLETED",
        )
        session.add(analysis)

        if job.lifecycle_status in _DEEP_ELIGIBLE_STATUSES:
            prev_status = (
                job.lifecycle_status.value
                if hasattr(job.lifecycle_status, "value")
                else str(job.lifecycle_status)
            )
            job.lifecycle_status = JobLifecycleStatus.DEEP_ANALYZED
            await record_audit_event(
                session,
                actor_type="SYSTEM",
                actor_id="deep_analyzer",
                action="JOB_DEEP_ANALYZED",
                entity_type="job",
                entity_id=str(job.id),
                before_json={"lifecycle_status": prev_status},
                after_json={"lifecycle_status": JobLifecycleStatus.DEEP_ANALYZED.value},
                reason=f"Deep analysis completed ({validated.recommended_action}).",
                correlation_id=correlation_id,
            )

        await session.flush()
        if commit:
            await session.commit()
            await session.refresh(analysis)

        logger.info(
            "Deep analysis persisted",
            extra={
                "entity_id": str(job.id),
                "recommended_action": validated.recommended_action,
                "model": response.model,
            },
        )
        return DeepAnalysisResult(
            analysis=analysis,
            output=validated,
            provider_request_id=response.provider_request_id,
        )
