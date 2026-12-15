"""Pydantic request and response schemas for Source Registry endpoints and services."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.db.models.enums import (
    AccessMethod,
    PolicyStatus,
    SourceFitStatus,
    SourceHealthStatus,
    SourceType,
)


class SourceCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=255)
    source_type: SourceType
    base_url: str = Field(min_length=1, max_length=2048)
    access_method: AccessMethod
    scan_interval_seconds: int = Field(default=3600, ge=60, le=604800)
    rate_limit_rpm: int | None = Field(default=None, ge=1, le=600)
    policy_evidence_url: str | None = Field(default=None, max_length=2048)
    source_fit_status: SourceFitStatus = SourceFitStatus.UNKNOWN
    target_markets: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    project_types_supported: list[str] = Field(default_factory=list)
    config_json: dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(default="Registered candidate source for policy review", min_length=3, max_length=500)

    @field_validator("name", "base_url", "reason")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be empty.")
        return cleaned


class SourceUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=255)
    source_type: SourceType | None = None
    base_url: str | None = Field(default=None, min_length=1, max_length=2048)
    access_method: AccessMethod | None = None
    scan_interval_seconds: int | None = Field(default=None, ge=60, le=604800)
    rate_limit_rpm: int | None = Field(default=None, ge=1, le=600)
    policy_evidence_url: str | None = Field(default=None, max_length=2048)
    enabled: bool | None = None
    source_fit_status: SourceFitStatus | None = None
    target_markets: list[str] | None = None
    languages: list[str] | None = None
    project_types_supported: list[str] | None = None
    config_json: dict[str, Any] | None = None
    reason: str = Field(default="Updated source configuration", min_length=3, max_length=500)


class SourceApproveRequest(BaseModel):
    policy_evidence_url: str = Field(min_length=1, max_length=2048)
    reason: str = Field(default="Source passed individual compliance policy review", min_length=3, max_length=500)
    enable: bool = True

    @field_validator("policy_evidence_url", "reason")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be empty.")
        return cleaned


class SourceActionRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class SourceReasonRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("Reason must be at least 3 characters.")
        return cleaned


class SourceScanRequest(BaseModel):
    page_limit: int = Field(default=25, ge=1, le=100)
    max_pages: int = Field(default=10, ge=1, le=50)
    reason: str | None = Field(default=None, max_length=500)


class SourceData(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    source_type: SourceType
    base_url: str
    access_method: AccessMethod
    policy_status: PolicyStatus
    policy_evidence_url: str | None = None
    policy_reviewed_by: str | None = None
    policy_reviewed_at: datetime | None = None
    enabled: bool
    scan_interval_seconds: int
    rate_limit_rpm: int | None = None
    last_attempt_at: datetime | None = None
    last_success_at: datetime | None = None
    next_scan_at: datetime | None = None
    health_status: SourceHealthStatus
    consecutive_failures: int = 0
    source_fit_status: SourceFitStatus = SourceFitStatus.UNKNOWN
    target_markets: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    project_types_supported: list[str] = Field(default_factory=list)
    qualification_rate_pct: float = 0.0
    noise_rate_pct: float = 0.0
    failure_rate_pct: float = 0.0
    employee_rejection_rate_pct: float = 0.0
    config_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class SourceRunData(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source_id: uuid.UUID
    started_at: datetime
    finished_at: datetime | None = None
    status: str
    records_seen: int
    records_created: int
    records_updated: int
    error_code: str | None = None
    error_summary: str | None = None
    request_metadata_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
