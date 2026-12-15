"""Versioned Pydantic schemas for AI job analysis input/output envelopes."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

INPUT_SCHEMA_VERSION: Literal["job-analysis-input.v1"] = "job-analysis-input.v1"
OUTPUT_SCHEMA_VERSION: Literal["job-analysis-output.v1"] = "job-analysis-output.v1"
OUTPUT_SCHEMA_VERSION_V2: Literal["job-analysis-output.v2"] = "job-analysis-output.v2"
MAX_BATCH_JOBS = 30

DemandTypeLiteral = Literal["active", "potential", "unknown"]
SkillImportanceLiteral = Literal["required", "preferred", "nice_to_have"]
EngagementTypeLiteral = Literal[
    "freelance", "contract", "project", "part_time", "full_time", "unknown"
]
RemoteStatusLiteral = Literal["remote", "hybrid", "onsite", "unknown"]
EngagementModelLiteral = Literal[
    "freelance_project", "freelance_contract", "employee", "unknown"
]
EmploymentTermLiteral = Literal[
    "one_off", "short_term", "ongoing", "permanent", "unknown"
]
DeliveryModeLiteral = Literal["remote", "onsite", "hybrid", "unknown"]
ScopeTypeLiteral = Literal[
    "defined_deliverables", "ongoing_responsibilities", "mixed", "unknown"
]
DurationBucketLiteral = Literal[
    "micro_1_5_days", "short_1_8_weeks", "over_8_weeks", "unknown"
]
BudgetStatusLiteral = Literal["known", "unknown", "not_applicable"]
CapabilityFitLiteral = Literal["strong", "partial", "weak", "none", "unknown"]
RiskSeverityLiteral = Literal["low", "medium", "high", "critical"]


def _normalize_enum_token(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip().lower().replace("-", "_").replace(" ", "_")
    return value


class JobAnalysisInputItem(BaseModel):
    """Single job payload inside the versioned AI analysis input envelope."""

    model_config = ConfigDict(extra="forbid")

    job_id: UUID
    source_id: UUID
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    country_evidence: list[dict[str, Any]] = Field(default_factory=list)
    remote_evidence: list[dict[str, Any]] = Field(default_factory=list)
    contract_evidence: list[dict[str, Any]] = Field(default_factory=list)
    budget_evidence: list[dict[str, Any]] = Field(default_factory=list)
    freshness_evidence: list[dict[str, Any]] = Field(default_factory=list)
    service_catalog_version: str = Field(default="v1", min_length=1, max_length=32)
    capability_matrix_version: str = Field(default="v1", min_length=1, max_length=32)


class JobAnalysisInputEnvelope(BaseModel):
    """Versioned batch input envelope sent to Gemini initial analysis."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["job-analysis-input.v1"] = INPUT_SCHEMA_VERSION
    jobs: list[JobAnalysisInputItem] = Field(min_length=1, max_length=MAX_BATCH_JOBS)

    @model_validator(mode="after")
    def _reject_duplicate_job_ids(self) -> JobAnalysisInputEnvelope:
        seen: set[UUID] = set()
        duplicates: list[str] = []
        for job in self.jobs:
            if job.job_id in seen:
                duplicates.append(str(job.job_id))
            seen.add(job.job_id)
        if duplicates:
            raise ValueError(f"Duplicate job_id values in input envelope: {duplicates}")
        return self


class RequiredSkillItem(BaseModel):
    """Extracted skill requirement linked to evidence IDs."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    importance: SkillImportanceLiteral = "required"
    evidence_ids: list[str] = Field(default_factory=list)

    @field_validator("importance", mode="before")
    @classmethod
    def _normalize_importance(cls, value: Any) -> Any:
        return _normalize_enum_token(value)


class DurationEstimate(BaseModel):
    """Estimated project duration range with explicit confidence."""

    model_config = ConfigDict(extra="forbid")

    min_days: int | None = Field(default=None, ge=0)
    max_days: int | None = Field(default=None, ge=0)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _validate_range(self) -> DurationEstimate:
        if (
            self.min_days is not None
            and self.max_days is not None
            and self.max_days < self.min_days
        ):
            raise ValueError("duration.max_days must be >= duration.min_days.")
        return self


class BudgetEstimate(BaseModel):
    """Explicit budget extraction where absent values stay explicit 'unknown'."""

    model_config = ConfigDict(extra="forbid")

    status: BudgetStatusLiteral = "unknown"
    min: float | None = Field(default=None, ge=0.0)
    max: float | None = Field(default=None, ge=0.0)
    currency: str | None = Field(default=None, max_length=10)

    @field_validator("status", mode="before")
    @classmethod
    def _normalize_status(cls, value: Any) -> Any:
        return _normalize_enum_token(value)

    @field_validator("currency", mode="before")
    @classmethod
    def _normalize_currency(cls, value: Any) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip().upper()
        return cleaned or None

    @model_validator(mode="after")
    def _validate_budget(self) -> BudgetEstimate:
        if self.min is not None and self.max is not None and self.max < self.min:
            raise ValueError("budget.max must be >= budget.min.")
        return self


class CapabilityMatchItem(BaseModel):
    """Mapping of extracted job requirements against operator capability entries."""

    model_config = ConfigDict(extra="forbid")

    capability_id: str = Field(min_length=1, max_length=128)
    fit: CapabilityFitLiteral = "unknown"
    reason: str = Field(default="", max_length=1000)

    @field_validator("fit", mode="before")
    @classmethod
    def _normalize_fit(cls, value: Any) -> Any:
        return _normalize_enum_token(value)


class RiskItem(BaseModel):
    """Identified delivery, scope, or compliance risk linked to evidence."""

    model_config = ConfigDict(extra="forbid")

    type: str = Field(min_length=1, max_length=128)
    severity: RiskSeverityLiteral = "medium"
    evidence_ids: list[str] = Field(default_factory=list)

    @field_validator("severity", mode="before")
    @classmethod
    def _normalize_severity(cls, value: Any) -> Any:
        return _normalize_enum_token(value)


class JobAnalysisResultItem(BaseModel):
    """Strictly validated per-job extraction result keyed by job_id."""

    model_config = ConfigDict(extra="forbid")

    job_id: UUID
    demand_type: DemandTypeLiteral = "unknown"
    required_skills: list[RequiredSkillItem] = Field(default_factory=list)
    deliverables: list[str] = Field(default_factory=list)
    engagement_type: EngagementTypeLiteral = "unknown"
    remote_status: RemoteStatusLiteral = "unknown"
    duration: DurationEstimate = Field(default_factory=DurationEstimate)
    budget: BudgetEstimate = Field(default_factory=BudgetEstimate)
    capability_matches: list[CapabilityMatchItem] = Field(default_factory=list)
    risks: list[RiskItem] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)
    evidence_ids: list[str] = Field(default_factory=list)

    @field_validator("demand_type", "engagement_type", "remote_status", mode="before")
    @classmethod
    def _normalize_enums(cls, value: Any) -> Any:
        return _normalize_enum_token(value)


class JobAnalysisOutputEnvelope(BaseModel):
    """Versioned batch output envelope returned by Gemini initial analysis."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["job-analysis-output.v1"] = OUTPUT_SCHEMA_VERSION
    results: list[JobAnalysisResultItem] = Field(default_factory=list)


class JobAnalysisResultItemV2(BaseModel):
    """Strictly validated v2 per-job extraction result with independent taxonomy axes."""

    model_config = ConfigDict(extra="forbid")

    job_id: UUID
    engagement_model: EngagementModelLiteral = "unknown"
    employment_term: EmploymentTermLiteral = "unknown"
    delivery_mode: DeliveryModeLiteral = "unknown"
    scope_type: ScopeTypeLiteral = "unknown"
    duration_bucket: DurationBucketLiteral = "unknown"
    demand_type: DemandTypeLiteral = "unknown"
    required_skills: list[RequiredSkillItem] = Field(default_factory=list)
    deliverables: list[str] = Field(default_factory=list)
    ongoing_responsibilities: list[str] = Field(default_factory=list)
    freelance_evidence: list[str] = Field(default_factory=list)
    employment_evidence: list[str] = Field(default_factory=list)
    onsite_travel_evidence: list[str] = Field(default_factory=list)
    location_evidence: list[str] = Field(default_factory=list)
    duration: DurationEstimate = Field(default_factory=DurationEstimate)
    budget: BudgetEstimate = Field(default_factory=BudgetEstimate)
    capability_matches: list[CapabilityMatchItem] = Field(default_factory=list)
    risks: list[RiskItem] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    classification_reason: str = Field(default="", max_length=2000)
    confidence: float = Field(ge=0.0, le=1.0)
    evidence_ids: list[str] = Field(default_factory=list)

    @field_validator(
        "engagement_model",
        "employment_term",
        "delivery_mode",
        "scope_type",
        "duration_bucket",
        "demand_type",
        mode="before",
    )
    @classmethod
    def _normalize_enums(cls, value: Any) -> Any:
        return _normalize_enum_token(value)


class JobAnalysisOutputEnvelopeV2(BaseModel):
    """Versioned v2 batch output envelope returned by Gemini initial analysis."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["job-analysis-output.v2"] = OUTPUT_SCHEMA_VERSION_V2
    results: list[JobAnalysisResultItemV2] = Field(default_factory=list)


def compute_input_hash(
    item: JobAnalysisInputItem,
    *,
    prompt_version: str,
    schema_version: str = INPUT_SCHEMA_VERSION,
) -> str:
    """Compute a deterministic SHA-256 hash for an analyzed job input payload."""
    canonical = {
        "schema_version": schema_version,
        "prompt_version": prompt_version,
        "item": item.model_dump(mode="json"),
    }
    encoded = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
