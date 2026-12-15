"""Canonical API response envelopes and Pydantic request/response schemas."""

from __future__ import annotations

import math
import uuid
from datetime import datetime
from typing import Any, Generic, Literal, TypeVar

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.integrations.gemini.pool import GeminiPoolSlotStatusData

T = TypeVar("T")

CapabilityLevelLiteral = Literal[
    "L1_PROVEN",
    "L2_AI_ASSISTED",
    "L3_EXPERIMENTAL",
    "L4_OUT_OF_SCOPE",
]
OutreachModeLiteral = Literal["shadow", "approval", "auto"]


class ResponseMeta(BaseModel):
    """Envelope metadata carrying request correlation ID and optional pagination."""

    request_id: str = ""
    page: int | None = None
    page_size: int | None = None
    total: int | None = None
    total_pages: int | None = None


class ApiResponse(BaseModel, Generic[T]):
    """Standard success envelope: {"data": ..., "meta": {"request_id": ...}}."""

    data: T
    meta: ResponseMeta


class ErrorBody(BaseModel):
    """Structured error detail object."""

    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorResponse(BaseModel):
    """Standard error envelope: {"error": {...}, "meta": {"request_id": ...}}."""

    error: ErrorBody
    meta: ResponseMeta


def build_meta(
    request: Request,
    *,
    page: int | None = None,
    page_size: int | None = None,
    total: int | None = None,
) -> ResponseMeta:
    """Construct ResponseMeta using request.state.request_id."""
    request_id = str(getattr(request.state, "request_id", "") or "")
    total_pages: int | None = None
    if total is not None and page_size is not None and page_size > 0:
        total_pages = math.ceil(total / page_size)
    return ResponseMeta(
        request_id=request_id,
        page=page,
        page_size=page_size,
        total=total,
        total_pages=total_pages,
    )


def envelope(
    request: Request,
    data: T,
    *,
    page: int | None = None,
    page_size: int | None = None,
    total: int | None = None,
) -> dict[str, Any]:
    """Return a serialized success response dict excluding unset pagination keys."""
    meta = build_meta(request, page=page, page_size=page_size, total=total)
    return {
        "data": data,
        "meta": meta.model_dump(exclude_none=True),
    }


# --- Health ---


class DependencyCheck(BaseModel):
    status: Literal["ok", "failed", "stale_or_absent"]
    detail: str | None = None


class HealthLiveData(BaseModel):
    status: Literal["live"] = "live"
    service: str = "api"
    timestamp: datetime


class HealthReadyData(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: dict[str, DependencyCheck]
    outreach_mode: OutreachModeLiteral
    outreach_global_pause: bool
    timestamp: datetime


class HealthMetricsData(BaseModel):
    dlq_pending_count: int = Field(ge=0)
    jobs_by_lifecycle: dict[str, int] = Field(default_factory=dict)
    failed_sources_count: int = Field(ge=0)
    auto_disabled_sources_count: int = Field(ge=0)
    worker_heartbeat_age_seconds: float | None = None


# --- Auth ---


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)

    @field_validator("username")
    @classmethod
    def _strip_username(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Username must not be empty.")
        return cleaned


class TokenData(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in_seconds: int
    operator: OperatorProfile


class OperatorProfile(BaseModel):
    username: str
    role: str = "operator"
    outreach_mode: OutreachModeLiteral = "shadow"
    outreach_global_pause: bool = True
    gmail_mcp_allow_send: bool = False


# --- Settings ---


class SettingsStateData(BaseModel):
    outreach_mode: OutreachModeLiteral
    gmail_mcp_allow_send: bool
    effective_send_enabled: bool
    outreach_global_pause: bool
    discovery_pause: bool
    ai_pause: bool
    deep_analysis_daily_quota: int
    outreach_daily_cap: int = 5
    source_default_rate_limit_rpm: int
    raw_retention_days: int
    timezone: str
    language_preference: str
    gemini_rotation_strategy: str = "sticky"
    ai_key_pool: list[GeminiPoolSlotStatusData] = Field(default_factory=list)
    persisted_overrides: dict[str, Any] = Field(default_factory=dict)


class SettingsPatchRequest(BaseModel):
    outreach_mode: OutreachModeLiteral | None = None
    outreach_global_pause: bool | None = None
    discovery_pause: bool | None = None
    ai_pause: bool | None = None
    deep_analysis_daily_quota: int | None = Field(default=None, ge=0, le=500)
    outreach_daily_cap: int | None = Field(default=None, ge=0, le=500)
    source_default_rate_limit_rpm: int | None = Field(default=None, ge=1, le=600)
    raw_retention_days: int | None = Field(default=None, ge=1, le=365)
    timezone: str | None = Field(default=None, min_length=2, max_length=64)
    language_preference: Literal["en", "vi"] | None = None
    reason: str = Field(min_length=3, max_length=500)
    confirm_high_risk: bool = False
    extra_settings: dict[str, Any] | None = None

    @field_validator("outreach_mode", mode="before")
    @classmethod
    def _normalize_mode(cls, value: Any) -> Any:
        if isinstance(value, str):
            cleaned = value.strip().lower()
            if cleaned == "controlled_auto":
                return "auto"
            return cleaned
        return value

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("Audit reason must be at least 3 characters.")
        return cleaned


# --- Capabilities ---


class CapabilityCreateRequest(BaseModel):
    service_group: str = Field(min_length=2, max_length=128)
    capability_name: str = Field(min_length=2, max_length=255)
    level: CapabilityLevelLiteral
    evidence_description: str = Field(default="", max_length=2000)
    limitations: str = Field(default="", max_length=2000)
    active: bool = True
    version: str = Field(default="v1", min_length=1, max_length=32)
    reason: str = Field(default="Created capability entry", min_length=3, max_length=500)

    @model_validator(mode="after")
    def _validate_evidence_for_l1_l2(self) -> CapabilityCreateRequest:
        if self.level in {"L1_PROVEN", "L2_AI_ASSISTED"}:
            if not self.evidence_description or not self.evidence_description.strip():
                raise ValueError("evidence_description is required for L1_PROVEN and L2_AI_ASSISTED capabilities.")
            if not self.limitations or not self.limitations.strip():
                raise ValueError("limitations is required for L1_PROVEN and L2_AI_ASSISTED capabilities.")
        return self


class CapabilityUpdateRequest(BaseModel):
    service_group: str | None = Field(default=None, min_length=2, max_length=128)
    capability_name: str | None = Field(default=None, min_length=2, max_length=255)
    level: CapabilityLevelLiteral | None = None
    evidence_description: str | None = Field(default=None, max_length=2000)
    limitations: str | None = Field(default=None, max_length=2000)
    active: bool | None = None
    reason: str = Field(min_length=3, max_length=500)


class CapabilityData(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    service_group: str
    capability_name: str
    level: str
    evidence_description: str = ""
    limitations: str = ""
    active: bool
    version: str = "v1"


# --- Audit ---


class AuditEventData(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    actor_type: str
    actor_id: str | None = None
    action: str
    entity_type: str
    entity_id: str | None = None
    before_json: dict[str, Any] | None = None
    after_json: dict[str, Any] | None = None
    reason: str | None = None
    correlation_id: str | None = None
    created_at: datetime


# --- DLQ ---


class DlqActionRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class DlqDiscardRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("Discard reason must be at least 3 characters.")
        return cleaned


class DlqItemData(BaseModel):
    id: uuid.UUID
    queue_name: str = "default"
    task_name: str
    entity_type: str | None = None
    entity_id: str | None = None
    idempotency_key: str | None = None
    payload_json: dict[str, Any] = Field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None
    retry_count: int = 0
    status: str
    correlation_id: str | None = None
    created_at: datetime | None = None
    resolved_at: datetime | None = None
    resolved_by: str | None = None


# --- Jobs & Qualification ---


JobDispositionLiteral = Literal["PRIORITY", "REVIEW", "REJECT"]


class JobSummaryData(BaseModel):
    id: uuid.UUID
    title: str
    source_id: uuid.UUID | None = None
    source_name: str
    canonical_url: str | None = None
    country_code: str | None = None
    demand_type: str
    remote_status: str
    engagement_type: str
    engagement_model: str | None = None
    employment_term: str | None = None
    delivery_mode: str | None = None
    scope_type: str | None = None
    duration_bucket: str | None = None
    eligibility_status: str | None = None
    eligibility_reason_codes: list[str] = Field(default_factory=list)
    classification_confidence: float | None = None
    classification_reason: str | None = None
    duration_label: str | None = None
    budget_status: str
    budget_label: str | None = None
    total_score: float | None = None
    disposition: JobDispositionLiteral | None = None
    hiring_status: str
    last_verified_at: datetime | None = None
    contact_status: str
    lifecycle_status: str
    discovered_at: datetime


class JobEvidenceData(BaseModel):
    id: uuid.UUID
    evidence_type: str
    field_name: str
    quoted_text: str
    source_url: str
    observed_at: datetime
    confidence: float


class JobAnalysisData(BaseModel):
    id: uuid.UUID
    analysis_kind: str
    analysis_version: str
    provider: str
    model: str
    prompt_version: str
    schema_version: str
    confidence: float
    status: str
    result_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class JobScoreBreakdownData(BaseModel):
    id: uuid.UUID
    score_version: str
    total_score: float
    skill_fit_score: float
    scope_score: float
    demand_score: float
    budget_score: float
    contact_score: float
    delivery_fit_score: float
    disposition: JobDispositionLiteral
    is_manual_override: bool
    override_reason: str | None = None
    overridden_by: str | None = None
    reason_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class JobContactData(BaseModel):
    id: uuid.UUID
    job_id: uuid.UUID
    email_address: str | None = None
    email_normalized: str | None = None
    contact_name: str | None = None
    contact_role: str | None = None
    contact_type: str | None = None
    contact_status: str
    evidence_url: str | None = None
    evidence_text: str | None = None
    verified_at: datetime | None = None
    verification_method: str | None = None


class JobNoteData(BaseModel):
    id: uuid.UUID
    job_id: uuid.UUID
    author: str
    note_text: str
    created_at: datetime
    updated_at: datetime | None = None


class JobDetailData(JobSummaryData):
    external_id: str | None = None
    canonical_url: str
    description: str
    location_text: str | None = None
    duration_min_days: int | None = None
    duration_max_days: int | None = None
    budget_min: float | None = None
    budget_max: float | None = None
    budget_currency: str | None = None
    posted_at: datetime | None = None
    last_activity_at: datetime | None = None
    last_verified_at: datetime | None = None
    next_check_at: datetime | None = None
    availability_confidence: float = 0.0
    application_count: int | None = None
    evidences: list[JobEvidenceData] = Field(default_factory=list)
    analyses: list[JobAnalysisData] = Field(default_factory=list)
    latest_score: JobScoreBreakdownData | None = None
    scores: list[JobScoreBreakdownData] = Field(default_factory=list)
    contacts: list[JobContactData] = Field(default_factory=list)
    notes: list[JobNoteData] = Field(default_factory=list)
    audit_events: list[AuditEventData] = Field(default_factory=list)


class JobDispositionPatchRequest(BaseModel):
    disposition: JobDispositionLiteral
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("disposition", mode="before")
    @classmethod
    def _normalize_disposition(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("Disposition override reason must be at least 3 characters.")
        return cleaned


class JobReanalyzeRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)
    analysis_kind: Literal["INITIAL_BATCH", "DEEP_ANALYSIS"] = "INITIAL_BATCH"

    @field_validator("analysis_kind", mode="before")
    @classmethod
    def _normalize_kind(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value


class JobReanalyzeResponseData(BaseModel):
    queued: bool
    job_id: str


class JobArchiveRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class JobNoteCreateRequest(BaseModel):
    note_text: str = Field(min_length=1, max_length=4000)

    @field_validator("note_text")
    @classmethod
    def _strip_note(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("note_text must not be empty.")
        return cleaned


class JobDraftRequest(BaseModel):
    language: Literal["en", "vi"] | None = None
    contact_id: uuid.UUID | None = None

    @field_validator("language", mode="before")
    @classmethod
    def _normalize_language(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower()
        return value


# --- Priority Queue ---


class PriorityQueueItemData(BaseModel):
    id: uuid.UUID
    job_id: uuid.UUID
    job_title: str
    source_name: str | None = None
    priority_rank: int
    score_snapshot: float
    evidence_confidence: float
    freshness_at: datetime | None = None
    status: str
    scheduled_at: datetime | None = None


class PriorityQueueResponseData(BaseModel):
    items: list[PriorityQueueItemData] = Field(default_factory=list)
    daily_quota_limit: int
    daily_quota_used: int
    daily_quota_remaining: int


# --- Suppressions ---


class SuppressionCreateRequest(BaseModel):
    email: str | None = Field(default=None, max_length=320)
    domain: str | None = Field(default=None, max_length=255)
    reason: str = Field(min_length=3, max_length=500)
    source: str = Field(default="manual", min_length=1, max_length=128)

    @model_validator(mode="after")
    def _require_email_or_domain(self) -> SuppressionCreateRequest:
        has_email = bool(self.email and self.email.strip())
        has_domain = bool(self.domain and self.domain.strip())
        if not has_email and not has_domain:
            raise ValueError("Either email or domain must be provided.")
        return self


class SuppressionDeactivateRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class SuppressionEntryData(BaseModel):
    id: uuid.UUID
    email_normalized: str | None = None
    domain: str | None = None
    reason: str
    source: str
    active: bool
    created_at: datetime
    updated_at: datetime | None = None


# --- Outreach ---


class PolicyGateCheckData(BaseModel):
    gate_key: str
    label: str
    passed: bool
    detail: str | None = None


class OutreachDraftData(BaseModel):
    id: uuid.UUID
    job_id: uuid.UUID
    job_title: str | None = None
    contact_id: uuid.UUID
    recipient_email: str | None = None
    contact_status: str | None = None
    provider: str
    language: str
    subject: str
    body_text: str
    draft_status: str
    sending_mode_at_creation: str
    approval_status: str
    approval_version_hash: str | None = None
    approved_by: str | None = None
    approved_at: datetime | None = None
    sent_at: datetime | None = None
    provider_message_id: str | None = None
    provider_thread_id: str | None = None
    reply_status: str
    follow_up_count: int = 0
    next_follow_up_at: datetime | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    evidence_snippets: list[JobEvidenceData] = Field(default_factory=list)
    template_version: str | None = None
    last_error: str | None = None
    policy_gates: list[PolicyGateCheckData] | None = None
    created_at: datetime
    updated_at: datetime | None = None


class OutreachDraftUpdateRequest(BaseModel):
    subject: str = Field(min_length=3, max_length=200)
    body_text: str = Field(min_length=10, max_length=4000)


class OutreachApproveRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class OutreachRejectRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("Rejection reason must be at least 3 characters.")
        return cleaned


class OutreachPauseRequest(BaseModel):
    paused: bool
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("Pause reason must be at least 3 characters.")
        return cleaned


class OutreachPauseResponseData(BaseModel):
    paused: bool


class OutreachEventData(BaseModel):
    id: uuid.UUID
    draft_id: str | None = None
    job_id: str | None = None
    event_type: str
    actor_id: str | None = None
    detail: str | None = None
    provider_message_id: str | None = None
    provider_thread_id: str | None = None
    created_at: datetime


# --- Dashboard & Reporting ---


class PauseSwitchesData(BaseModel):
    discovery_paused: bool
    ai_paused: bool
    outreach_paused: bool
    global_send_pause: bool


class WorkerHealthData(BaseModel):
    name: str
    status: Literal["OK", "DEGRADED", "DOWN", "PAUSED"]
    last_heartbeat_at: str | None = None
    queue_depth: int = 0
    processed_today: int = 0
    dlq_pending: int = 0
    detail: str | None = None


class ActionAlertData(BaseModel):
    id: str
    severity: Literal["INFO", "WARNING", "DANGER"]
    code: str
    message: str
    href: str | None = None
    created_at: str | None = None


class DashboardSummaryData(BaseModel):
    time_range: str
    range_start_utc: str
    range_end_utc: str
    discovered_jobs: int
    unique_jobs: int
    qualified_jobs: int
    gmail_ready_jobs: int
    platform_only_jobs: int
    drafts_created: int
    emails_sent: int
    replies_total: int
    positive_replies: int
    projects_won: int
    sending_mode: str
    gmail_mcp_allow_send: bool
    pauses: PauseSwitchesData
    workers: list[WorkerHealthData] = Field(default_factory=list)
    alerts: list[ActionAlertData] = Field(default_factory=list)


class FunnelStageMetricData(BaseModel):
    key: str
    label: str
    count: int
    denominator_count: int
    denominator_label: str
    conversion_rate_pct: float
    note: str | None = None


class DashboardFunnelData(BaseModel):
    time_range: str
    range_start_utc: str
    range_end_utc: str
    stages: list[FunnelStageMetricData] = Field(default_factory=list)
    drafts_created: int
    emails_sent: int
    gmail_ready_jobs: int
    platform_only_jobs: int


class SourceHealthData(BaseModel):
    source_id: str
    name: str
    source_type: str | None = None
    access_method: str | None = None
    policy_status: str
    enabled: bool
    health_status: str
    source_fit_status: str = "UNKNOWN"
    target_markets: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    project_types_supported: list[str] = Field(default_factory=list)
    last_attempt_at: str | None = None
    last_success_at: str | None = None
    next_scan_at: str | None = None
    discovered_count: int
    qualified_count: int
    rejected_count: int
    qualification_rate_pct: float
    noise_rate_pct: float
    failure_rate_pct: float
    employee_rejection_rate_pct: float = 0.0
    estimated_cost_usd: float | None = None
    recent_error: str | None = None
