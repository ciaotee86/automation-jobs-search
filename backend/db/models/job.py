"""Job, evidence, AI analysis, scoring, priority queue, and note ORM models."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    Uuid,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.db.base import (
    Base,
    CreatedAtMixin,
    JSONType,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    str_enum,
    utc_now,
)
from backend.db.models.enums import (
    AnalysisKind,
    BudgetStatus,
    ContactStatus,
    DeliveryMode,
    DemandType,
    Disposition,
    DurationBucket,
    EligibilityStatus,
    EmploymentTerm,
    EngagementModel,
    EngagementType,
    HiringStatus,
    JobLifecycleStatus,
    RemoteStatus,
    ScopeType,
)

if TYPE_CHECKING:
    from backend.db.models.outreach import Contact, OutreachMessage
    from backend.db.models.source import RawRecord, Source


class Job(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Canonical normalized job opportunity tracked across the 12-state lifecycle."""

    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint(
            "availability_confidence >= 0 AND availability_confidence <= 1",
            name="availability_confidence_range",
        ),
        CheckConstraint(
            "duration_min_days IS NULL OR duration_min_days >= 0",
            name="duration_min_non_negative",
        ),
        CheckConstraint(
            "duration_max_days IS NULL OR duration_max_days >= 0",
            name="duration_max_non_negative",
        ),
        CheckConstraint(
            "duration_min_days IS NULL OR duration_max_days IS NULL OR duration_max_days >= duration_min_days",
            name="duration_range_valid",
        ),
        CheckConstraint(
            "budget_min IS NULL OR budget_min >= 0",
            name="budget_min_non_negative",
        ),
        CheckConstraint(
            "budget_max IS NULL OR budget_max >= 0",
            name="budget_max_non_negative",
        ),
        CheckConstraint(
            "budget_min IS NULL OR budget_max IS NULL OR budget_max >= budget_min",
            name="budget_range_valid",
        ),
        CheckConstraint(
            "application_count IS NULL OR application_count >= 0",
            name="application_count_non_negative",
        ),
        CheckConstraint(
            "classification_confidence IS NULL OR (classification_confidence >= 0 AND classification_confidence <= 1)",
            name="classification_confidence_range",
        ),
        Index(
            "uq_jobs_primary_source_external_id",
            "primary_source_id",
            "external_id",
            unique=True,
            postgresql_where=text("external_id IS NOT NULL"),
            sqlite_where=text("external_id IS NOT NULL"),
        ),
        Index("ix_jobs_lifecycle_created", "lifecycle_status", "created_at"),
        Index(
            "ix_jobs_geo_engagement_remote",
            "country_code",
            "engagement_type",
            "remote_status",
        ),
        Index(
            "ix_jobs_v2_taxonomy",
            "engagement_model",
            "delivery_mode",
            "eligibility_status",
        ),
    )

    primary_source_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sources.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    external_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    canonical_url: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    demand_type: Mapped[DemandType] = mapped_column(
        str_enum(DemandType, length=32),
        nullable=False,
        default=DemandType.UNKNOWN,
        server_default=DemandType.UNKNOWN.value,
    )
    country_code: Mapped[str | None] = mapped_column(String(2), nullable=True)
    location_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    remote_status: Mapped[RemoteStatus] = mapped_column(
        str_enum(RemoteStatus, length=32),
        nullable=False,
        default=RemoteStatus.UNKNOWN,
        server_default=RemoteStatus.UNKNOWN.value,
    )
    engagement_type: Mapped[EngagementType] = mapped_column(
        str_enum(EngagementType, length=32),
        nullable=False,
        default=EngagementType.UNKNOWN,
        server_default=EngagementType.UNKNOWN.value,
    )
    engagement_model: Mapped[EngagementModel | None] = mapped_column(
        str_enum(EngagementModel, length=32),
        nullable=True,
    )
    employment_term: Mapped[EmploymentTerm | None] = mapped_column(
        str_enum(EmploymentTerm, length=32),
        nullable=True,
    )
    delivery_mode: Mapped[DeliveryMode | None] = mapped_column(
        str_enum(DeliveryMode, length=32),
        nullable=True,
    )
    scope_type: Mapped[ScopeType | None] = mapped_column(
        str_enum(ScopeType, length=32),
        nullable=True,
    )
    duration_bucket: Mapped[DurationBucket | None] = mapped_column(
        str_enum(DurationBucket, length=32),
        nullable=True,
    )
    eligibility_status: Mapped[EligibilityStatus | None] = mapped_column(
        str_enum(EligibilityStatus, length=32),
        nullable=True,
    )
    eligibility_reason_codes_json: Mapped[list[str] | None] = mapped_column(
        JSONType,
        nullable=True,
    )
    classification_confidence: Mapped[Decimal | None] = mapped_column(
        Numeric(4, 3),
        nullable=True,
    )
    classification_reason: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    duration_min_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_max_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    budget_min: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    budget_max: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    budget_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    budget_status: Mapped[BudgetStatus] = mapped_column(
        str_enum(BudgetStatus, length=32),
        nullable=False,
        default=BudgetStatus.UNKNOWN,
        server_default=BudgetStatus.UNKNOWN.value,
    )
    posted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_activity_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_check_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    hiring_status: Mapped[HiringStatus] = mapped_column(
        str_enum(HiringStatus, length=32),
        nullable=False,
        default=HiringStatus.UNKNOWN,
        server_default=HiringStatus.UNKNOWN.value,
    )
    availability_confidence: Mapped[Decimal] = mapped_column(
        Numeric(4, 3),
        nullable=False,
        default=Decimal("0.000"),
        server_default="0.000",
    )
    application_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    lifecycle_status: Mapped[JobLifecycleStatus] = mapped_column(
        str_enum(JobLifecycleStatus, length=32),
        nullable=False,
        default=JobLifecycleStatus.DISCOVERED,
        server_default=JobLifecycleStatus.DISCOVERED.value,
    )
    contact_status: Mapped[ContactStatus | None] = mapped_column(
        str_enum(ContactStatus, length=32),
        nullable=True,
    )
    dedupe_fingerprint: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        unique=True,
    )
    merged_into_job_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("jobs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    primary_source: Mapped[Source] = relationship(back_populates="jobs")
    merged_into_job: Mapped[Job | None] = relationship(
        remote_side="Job.id",
        foreign_keys=[merged_into_job_id],
    )
    evidences: Mapped[list[JobEvidence]] = relationship(
        back_populates="job",
        cascade="all, delete-orphan",
    )
    analyses: Mapped[list[JobAnalysis]] = relationship(
        back_populates="job",
        cascade="all, delete-orphan",
    )
    scores: Mapped[list[JobScore]] = relationship(
        back_populates="job",
        cascade="all, delete-orphan",
    )
    priority_queue_item: Mapped[PriorityQueueItem | None] = relationship(
        back_populates="job",
        uselist=False,
        cascade="all, delete-orphan",
    )
    contacts: Mapped[list[Contact]] = relationship(
        back_populates="job",
        cascade="all, delete-orphan",
    )
    outreach_messages: Mapped[list[OutreachMessage]] = relationship(
        back_populates="job",
        cascade="all, delete-orphan",
    )
    notes: Mapped[list[JobNote]] = relationship(
        back_populates="job",
        cascade="all, delete-orphan",
    )


class JobEvidence(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Immutable evidence span linking normalized claims back to raw source payloads."""

    __tablename__ = "job_evidence"
    __table_args__ = (
        CheckConstraint(
            "confidence >= 0 AND confidence <= 1",
            name="confidence_range",
        ),
        Index("ix_job_evidence_job_type", "job_id", "evidence_type"),
    )

    job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    raw_record_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("raw_records.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    evidence_type: Mapped[str] = mapped_column(String(64), nullable=False)
    field_name: Mapped[str] = mapped_column(String(128), nullable=False)
    quoted_text: Mapped[str] = mapped_column(Text, nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )
    confidence: Mapped[Decimal] = mapped_column(
        Numeric(4, 3),
        nullable=False,
        default=Decimal("1.000"),
        server_default="1.000",
    )

    job: Mapped[Job] = relationship(back_populates="evidences")
    raw_record: Mapped[RawRecord | None] = relationship(back_populates="evidences")


class JobAnalysis(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Versioned AI extraction or deep-analysis output keyed to a specific job."""

    __tablename__ = "job_analysis"
    __table_args__ = (
        CheckConstraint(
            "confidence >= 0 AND confidence <= 1",
            name="confidence_range",
        ),
        CheckConstraint(
            "latency_ms IS NULL OR latency_ms >= 0",
            name="latency_non_negative",
        ),
        CheckConstraint(
            "input_tokens IS NULL OR input_tokens >= 0",
            name="input_tokens_non_negative",
        ),
        CheckConstraint(
            "output_tokens IS NULL OR output_tokens >= 0",
            name="output_tokens_non_negative",
        ),
        CheckConstraint("retry_count >= 0", name="retry_count_non_negative"),
        Index("ix_job_analysis_job_kind_created", "job_id", "analysis_kind", "created_at"),
    )

    job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    analysis_kind: Mapped[AnalysisKind] = mapped_column(
        str_enum(AnalysisKind, length=32),
        nullable=False,
        default=AnalysisKind.INITIAL_BATCH,
        server_default=AnalysisKind.INITIAL_BATCH.value,
    )
    analysis_version: Mapped[str] = mapped_column(String(64), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(64), nullable=False)
    input_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    provider_request_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    retry_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    validation_errors_json: Mapped[list[Any] | dict[str, Any] | None] = mapped_column(
        JSONType, nullable=True
    )
    result_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    confidence: Mapped[Decimal] = mapped_column(
        Numeric(4, 3),
        nullable=False,
        default=Decimal("0.000"),
        server_default="0.000",
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="COMPLETED",
        server_default="COMPLETED",
    )

    job: Mapped[Job] = relationship(back_populates="analyses")


class JobScore(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Deterministic scoring breakdown and disposition record for a job."""

    __tablename__ = "job_scores"
    __table_args__ = (
        CheckConstraint(
            "total_score >= 0 AND total_score <= 100",
            name="total_score_range",
        ),
        CheckConstraint("skill_fit_score >= 0", name="skill_fit_score_non_negative"),
        CheckConstraint("scope_score >= 0", name="scope_score_non_negative"),
        CheckConstraint("demand_score >= 0", name="demand_score_non_negative"),
        CheckConstraint("budget_score >= 0", name="budget_score_non_negative"),
        CheckConstraint("contact_score >= 0", name="contact_score_non_negative"),
        CheckConstraint("delivery_fit_score >= 0", name="delivery_fit_score_non_negative"),
        Index("ix_job_scores_disposition_total", "disposition", "total_score"),
        Index("ix_job_scores_job_created", "job_id", "created_at"),
    )

    job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    score_version: Mapped[str] = mapped_column(String(64), nullable=False)
    total_score: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)
    skill_fit_score: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)
    scope_score: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)
    demand_score: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)
    budget_score: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)
    contact_score: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)
    delivery_fit_score: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)
    disposition: Mapped[Disposition] = mapped_column(
        str_enum(Disposition, length=32),
        nullable=False,
    )
    is_manual_override: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    override_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    overridden_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    reason_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )

    job: Mapped[Job] = relationship(back_populates="scores")


class PriorityQueueItem(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Persistent ranked overflow queue for qualified jobs awaiting deep analysis."""

    __tablename__ = "priority_queue_items"
    __table_args__ = (
        CheckConstraint("priority_rank >= 1", name="priority_rank_positive"),
        CheckConstraint("score_snapshot >= 0", name="score_snapshot_non_negative"),
        CheckConstraint(
            "evidence_confidence >= 0 AND evidence_confidence <= 1",
            name="evidence_confidence_range",
        ),
        Index("ix_priority_queue_status_rank", "status", "priority_rank"),
    )

    job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    priority_rank: Mapped[int] = mapped_column(Integer, nullable=False)
    score_snapshot: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)
    evidence_confidence: Mapped[Decimal] = mapped_column(
        Numeric(4, 3),
        nullable=False,
        default=Decimal("0.000"),
        server_default="0.000",
    )
    freshness_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="QUEUED",
        server_default="QUEUED",
    )
    scheduled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    job: Mapped[Job] = relationship(back_populates="priority_queue_item")


class JobNote(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Operator notes attached to a job record on the dashboard."""

    __tablename__ = "job_notes"
    __table_args__ = (Index("ix_job_notes_job_created", "job_id", "created_at"),)

    job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    author: Mapped[str] = mapped_column(String(255), nullable=False)
    note_text: Mapped[str] = mapped_column(Text, nullable=False)

    job: Mapped[Job] = relationship(back_populates="notes")
