"""Source registry, execution run, and immutable raw capture ORM models."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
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
    AccessMethod,
    PolicyStatus,
    SourceFitStatus,
    SourceHealthStatus,
    SourceType,
)

if TYPE_CHECKING:
    from backend.db.models.job import Job, JobEvidence


class Source(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Registered external job source governed by individual policy approval."""

    __tablename__ = "sources"
    __table_args__ = (
        CheckConstraint(
            "(NOT enabled) OR (policy_status = 'APPROVED')",
            name="enabled_requires_approved_policy",
        ),
        CheckConstraint(
            "scan_interval_seconds > 0",
            name="scan_interval_positive",
        ),
        CheckConstraint(
            "rate_limit_rpm IS NULL OR rate_limit_rpm > 0",
            name="rate_limit_rpm_positive",
        ),
        Index(
            "ix_sources_enabled_next_scan_policy",
            "enabled",
            "next_scan_at",
            "policy_status",
        ),
    )

    name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    source_type: Mapped[SourceType] = mapped_column(
        str_enum(SourceType, length=32),
        nullable=False,
    )
    base_url: Mapped[str] = mapped_column(Text, nullable=False)
    access_method: Mapped[AccessMethod] = mapped_column(
        str_enum(AccessMethod, length=32),
        nullable=False,
    )
    policy_status: Mapped[PolicyStatus] = mapped_column(
        str_enum(PolicyStatus, length=32),
        nullable=False,
        default=PolicyStatus.PENDING_REVIEW,
        server_default=PolicyStatus.PENDING_REVIEW.value,
    )
    policy_evidence_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    policy_reviewed_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    policy_reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    scan_interval_seconds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=3600,
        server_default="3600",
    )
    rate_limit_rpm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_success_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_scan_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    health_status: Mapped[SourceHealthStatus] = mapped_column(
        str_enum(SourceHealthStatus, length=32),
        nullable=False,
        default=SourceHealthStatus.HEALTHY,
        server_default=SourceHealthStatus.HEALTHY.value,
    )
    consecutive_failures: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    source_fit_status: Mapped[SourceFitStatus] = mapped_column(
        str_enum(SourceFitStatus, length=32),
        nullable=False,
        default=SourceFitStatus.UNKNOWN,
        server_default=SourceFitStatus.UNKNOWN.value,
    )
    target_markets_json: Mapped[list[str]] = mapped_column(
        JSONType,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    languages_json: Mapped[list[str]] = mapped_column(
        JSONType,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    project_types_json: Mapped[list[str]] = mapped_column(
        JSONType,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    config_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )

    runs: Mapped[list[SourceRun]] = relationship(
        back_populates="source",
        cascade="all, delete-orphan",
    )
    raw_records: Mapped[list[RawRecord]] = relationship(
        back_populates="source",
        cascade="all, delete-orphan",
    )
    jobs: Mapped[list[Job]] = relationship(back_populates="primary_source")


class SourceRun(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Audit and telemetry log for a single discovery run of a source."""

    __tablename__ = "source_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('RUNNING', 'SUCCESS', 'PARTIAL_SUCCESS', 'FAILED')",
            name="status_valid",
        ),
        CheckConstraint("records_seen >= 0", name="records_seen_non_negative"),
        CheckConstraint("records_created >= 0", name="records_created_non_negative"),
        CheckConstraint("records_updated >= 0", name="records_updated_non_negative"),
        Index("ix_source_runs_source_started", "source_id", "started_at"),
    )

    source_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sources.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="RUNNING",
        server_default="RUNNING",
    )
    records_seen: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    records_created: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    records_updated: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    request_metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONType,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )

    source: Mapped[Source] = relationship(back_populates="runs")
    raw_records: Mapped[list[RawRecord]] = relationship(back_populates="source_run")


class RawRecord(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Immutable raw payload captured from an approved source before processing."""

    __tablename__ = "raw_records"
    __table_args__ = (
        Index(
            "uq_raw_records_source_external_id",
            "source_id",
            "external_id",
            unique=True,
            postgresql_where=text("external_id IS NOT NULL"),
            sqlite_where=text("external_id IS NOT NULL"),
        ),
        Index("ix_raw_records_source_retrieved", "source_id", "retrieved_at"),
    )

    source_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sources.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    source_run_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("source_runs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    external_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    retrieved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )
    content_hash: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    payload_json: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    payload_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    retention_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )

    source: Mapped[Source] = relationship(back_populates="raw_records")
    source_run: Mapped[SourceRun | None] = relationship(back_populates="raw_records")
    evidences: Mapped[list[JobEvidence]] = relationship(back_populates="raw_record")
