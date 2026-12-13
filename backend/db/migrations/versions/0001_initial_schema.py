"""Initial PostgreSQL and SQLite schema for all 16 core tables.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_schema"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONType = sa.JSON().with_variant(
    postgresql.JSONB(astext_type=sa.Text()),
    "postgresql",
)


def upgrade() -> None:
    """Create all 16 domain tables, constraints, and indexes."""
    op.create_table(
        "sources",
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=False),
        sa.Column("access_method", sa.String(length=32), nullable=False),
        sa.Column(
            "policy_status",
            sa.String(length=32),
            server_default="PENDING_REVIEW",
            nullable=False,
        ),
        sa.Column("policy_evidence_url", sa.Text(), nullable=True),
        sa.Column("policy_reviewed_by", sa.String(length=255), nullable=True),
        sa.Column("policy_reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "enabled",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column(
            "scan_interval_seconds",
            sa.Integer(),
            server_default="3600",
            nullable=False,
        ),
        sa.Column("rate_limit_rpm", sa.Integer(), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_scan_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "health_status",
            sa.String(length=32),
            server_default="HEALTHY",
            nullable=False,
        ),
        sa.Column(
            "config_json",
            JSONType,
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(NOT enabled) OR (policy_status = 'APPROVED')",
            name="ck_sources_enabled_requires_approved_policy",
        ),
        sa.CheckConstraint(
            "scan_interval_seconds > 0",
            name="ck_sources_scan_interval_positive",
        ),
        sa.CheckConstraint(
            "rate_limit_rpm IS NULL OR rate_limit_rpm > 0",
            name="ck_sources_rate_limit_rpm_positive",
        ),
        sa.CheckConstraint(
            "source_type IN ('MARKETPLACE', 'JOB_BOARD', 'COMMUNITY', 'COMPANY_SITE', 'RFP')",
            name="ck_sources_sourcetype",
        ),
        sa.CheckConstraint(
            "access_method IN ('OFFICIAL_API', 'RSS', 'PUBLIC_WEB', 'MANUAL_IMPORT')",
            name="ck_sources_accessmethod",
        ),
        sa.CheckConstraint(
            "policy_status IN ('PENDING_REVIEW', 'APPROVED', 'BLOCKED', 'REVIEW_DUE')",
            name="ck_sources_policystatus",
        ),
        sa.CheckConstraint(
            "health_status IN ('HEALTHY', 'DEGRADED', 'FAILED', 'PAUSED')",
            name="ck_sources_sourcehealthstatus",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_sources"),
    )
    op.create_index("ix_sources_name", "sources", ["name"], unique=False)
    op.create_index(
        "ix_sources_enabled_next_scan_policy",
        "sources",
        ["enabled", "next_scan_at", "policy_status"],
        unique=False,
    )

    op.create_table(
        "capabilities",
        sa.Column("service_group", sa.String(length=128), nullable=False),
        sa.Column("capability_name", sa.String(length=255), nullable=False),
        sa.Column("level", sa.String(length=32), nullable=False),
        sa.Column(
            "evidence_description",
            sa.Text(),
            server_default="",
            nullable=False,
        ),
        sa.Column("limitations", sa.Text(), server_default="", nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("version", sa.String(length=32), server_default="v1", nullable=False),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "level IN ('L1_PROVEN', 'L2_AI_ASSISTED', 'L3_EXPERIMENTAL', 'L4_OUT_OF_SCOPE')",
            name="ck_capabilities_capabilitylevel",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_capabilities"),
        sa.UniqueConstraint(
            "service_group",
            "capability_name",
            "version",
            name="uq_capabilities_group_name_version",
        ),
    )

    op.create_table(
        "suppression_entries",
        sa.Column("email_normalized", sa.String(length=320), nullable=True),
        sa.Column("domain", sa.String(length=255), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("source", sa.String(length=128), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_suppression_entries"),
    )
    op.create_index(
        "ix_suppression_entries_domain",
        "suppression_entries",
        ["domain"],
        unique=False,
    )
    op.create_index(
        "ix_suppression_entries_domain_active",
        "suppression_entries",
        ["domain", "active"],
        unique=False,
    )
    op.create_index(
        "uq_suppression_active_email_normalized",
        "suppression_entries",
        ["email_normalized"],
        unique=True,
        postgresql_where=sa.text("active IS TRUE"),
        sqlite_where=sa.text("active = 1"),
    )

    op.create_table(
        "audit_events",
        sa.Column("actor_type", sa.String(length=64), nullable=False),
        sa.Column("actor_id", sa.String(length=255), nullable=False),
        sa.Column("action", sa.String(length=128), nullable=False),
        sa.Column("entity_type", sa.String(length=64), nullable=False),
        sa.Column("entity_id", sa.String(length=128), nullable=False),
        sa.Column("before_json", JSONType, nullable=True),
        sa.Column("after_json", JSONType, nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("correlation_id", sa.String(length=128), nullable=True),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_audit_events"),
    )
    op.create_index(
        "ix_audit_events_correlation_id",
        "audit_events",
        ["correlation_id"],
        unique=False,
    )
    op.create_index(
        "ix_audit_events_created_at",
        "audit_events",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_audit_events_entity",
        "audit_events",
        ["entity_type", "entity_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "system_settings",
        sa.Column("key", sa.String(length=128), nullable=False),
        sa.Column(
            "value_json",
            JSONType,
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("updated_by", sa.String(length=255), nullable=True),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint("version >= 1", name="ck_system_settings_version_positive"),
        sa.PrimaryKeyConstraint("id", name="pk_system_settings"),
        sa.UniqueConstraint("key", name="uq_system_settings_key"),
    )

    op.create_table(
        "dlq_items",
        sa.Column("queue_name", sa.String(length=64), nullable=False),
        sa.Column("task_name", sa.String(length=128), nullable=False),
        sa.Column("entity_type", sa.String(length=64), nullable=True),
        sa.Column("entity_id", sa.String(length=128), nullable=True),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column(
            "payload_json",
            JSONType,
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=False),
        sa.Column("retry_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("status", sa.String(length=32), server_default="PENDING", nullable=False),
        sa.Column("correlation_id", sa.String(length=128), nullable=True),
        sa.Column("resolved_by", sa.String(length=255), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "retry_count >= 0",
            name="ck_dlq_items_retry_count_non_negative",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'RETRYING', 'RESOLVED', 'DISCARDED')",
            name="ck_dlq_items_status_valid",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_dlq_items"),
    )
    op.create_index("ix_dlq_items_entity", "dlq_items", ["entity_type", "entity_id"], unique=False)
    op.create_index("ix_dlq_items_idempotency_key", "dlq_items", ["idempotency_key"], unique=False)
    op.create_index(
        "ix_dlq_items_status_created",
        "dlq_items",
        ["status", "created_at"],
        unique=False,
    )

    op.create_table(
        "source_runs",
        sa.Column("source_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=32), server_default="RUNNING", nullable=False),
        sa.Column("records_seen", sa.Integer(), server_default="0", nullable=False),
        sa.Column("records_created", sa.Integer(), server_default="0", nullable=False),
        sa.Column("records_updated", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.Column(
            "request_metadata_json",
            JSONType,
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('RUNNING', 'SUCCESS', 'PARTIAL_SUCCESS', 'FAILED')",
            name="ck_source_runs_status_valid",
        ),
        sa.CheckConstraint(
            "records_seen >= 0",
            name="ck_source_runs_records_seen_non_negative",
        ),
        sa.CheckConstraint(
            "records_created >= 0",
            name="ck_source_runs_records_created_non_negative",
        ),
        sa.CheckConstraint(
            "records_updated >= 0",
            name="ck_source_runs_records_updated_non_negative",
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["sources.id"],
            name="fk_source_runs_source_id_sources",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_source_runs"),
    )
    op.create_index("ix_source_runs_source_id", "source_runs", ["source_id"], unique=False)
    op.create_index(
        "ix_source_runs_source_started",
        "source_runs",
        ["source_id", "started_at"],
        unique=False,
    )

    op.create_table(
        "raw_records",
        sa.Column("source_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("source_run_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("external_id", sa.Text(), nullable=True),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("content_hash", sa.String(length=128), nullable=False),
        sa.Column("payload_json", JSONType, nullable=True),
        sa.Column("payload_text", sa.Text(), nullable=True),
        sa.Column("retention_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["sources.id"],
            name="fk_raw_records_source_id_sources",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_run_id"],
            ["source_runs.id"],
            name="fk_raw_records_source_run_id_source_runs",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_raw_records"),
    )
    op.create_index("ix_raw_records_content_hash", "raw_records", ["content_hash"], unique=False)
    op.create_index(
        "ix_raw_records_retention_expires_at",
        "raw_records",
        ["retention_expires_at"],
        unique=False,
    )
    op.create_index("ix_raw_records_source_id", "raw_records", ["source_id"], unique=False)
    op.create_index(
        "ix_raw_records_source_retrieved",
        "raw_records",
        ["source_id", "retrieved_at"],
        unique=False,
    )
    op.create_index(
        "ix_raw_records_source_run_id",
        "raw_records",
        ["source_run_id"],
        unique=False,
    )
    op.create_index(
        "uq_raw_records_source_external_id",
        "raw_records",
        ["source_id", "external_id"],
        unique=True,
        postgresql_where=sa.text("external_id IS NOT NULL"),
        sqlite_where=sa.text("external_id IS NOT NULL"),
    )

    op.create_table(
        "jobs",
        sa.Column("primary_source_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("external_id", sa.Text(), nullable=True),
        sa.Column("canonical_url", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("demand_type", sa.String(length=32), server_default="UNKNOWN", nullable=False),
        sa.Column("country_code", sa.String(length=2), nullable=True),
        sa.Column("location_text", sa.Text(), nullable=True),
        sa.Column("remote_status", sa.String(length=32), server_default="UNKNOWN", nullable=False),
        sa.Column(
            "engagement_type",
            sa.String(length=32),
            server_default="UNKNOWN",
            nullable=False,
        ),
        sa.Column("duration_min_days", sa.Integer(), nullable=True),
        sa.Column("duration_max_days", sa.Integer(), nullable=True),
        sa.Column("budget_min", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("budget_max", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("budget_currency", sa.String(length=3), nullable=True),
        sa.Column("budget_status", sa.String(length=32), server_default="UNKNOWN", nullable=False),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_check_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("hiring_status", sa.String(length=32), server_default="UNKNOWN", nullable=False),
        sa.Column(
            "availability_confidence",
            sa.Numeric(precision=4, scale=3),
            server_default="0.000",
            nullable=False,
        ),
        sa.Column("application_count", sa.Integer(), nullable=True),
        sa.Column(
            "lifecycle_status",
            sa.String(length=32),
            server_default="DISCOVERED",
            nullable=False,
        ),
        sa.Column("contact_status", sa.String(length=32), nullable=True),
        sa.Column("dedupe_fingerprint", sa.String(length=255), nullable=False),
        sa.Column("merged_into_job_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "availability_confidence >= 0 AND availability_confidence <= 1",
            name="ck_jobs_availability_confidence_range",
        ),
        sa.CheckConstraint(
            "duration_min_days IS NULL OR duration_min_days >= 0",
            name="ck_jobs_duration_min_non_negative",
        ),
        sa.CheckConstraint(
            "duration_max_days IS NULL OR duration_max_days >= 0",
            name="ck_jobs_duration_max_non_negative",
        ),
        sa.CheckConstraint(
            "duration_min_days IS NULL OR duration_max_days IS NULL OR duration_max_days >= duration_min_days",
            name="ck_jobs_duration_range_valid",
        ),
        sa.CheckConstraint(
            "budget_min IS NULL OR budget_min >= 0",
            name="ck_jobs_budget_min_non_negative",
        ),
        sa.CheckConstraint(
            "budget_max IS NULL OR budget_max >= 0",
            name="ck_jobs_budget_max_non_negative",
        ),
        sa.CheckConstraint(
            "budget_min IS NULL OR budget_max IS NULL OR budget_max >= budget_min",
            name="ck_jobs_budget_range_valid",
        ),
        sa.CheckConstraint(
            "application_count IS NULL OR application_count >= 0",
            name="ck_jobs_application_count_non_negative",
        ),
        sa.CheckConstraint(
            "demand_type IN ('ACTIVE', 'POTENTIAL', 'UNKNOWN')",
            name="ck_jobs_demandtype",
        ),
        sa.CheckConstraint(
            "remote_status IN ('REMOTE', 'HYBRID', 'ONSITE', 'UNKNOWN')",
            name="ck_jobs_remotestatus",
        ),
        sa.CheckConstraint(
            "engagement_type IN ('FREELANCE', 'CONTRACT', 'PROJECT', 'PART_TIME', 'FULL_TIME', 'UNKNOWN')",
            name="ck_jobs_engagementtype",
        ),
        sa.CheckConstraint(
            "budget_status IN ('KNOWN', 'UNKNOWN', 'NOT_APPLICABLE')",
            name="ck_jobs_budgetstatus",
        ),
        sa.CheckConstraint(
            "hiring_status IN ('OPEN', 'CLOSED', 'FILLED', 'AWARDED', 'DELISTED', 'UNKNOWN')",
            name="ck_jobs_hiringstatus",
        ),
        sa.CheckConstraint(
            "lifecycle_status IN ('DISCOVERED', 'PREFILTERED', 'ANALYSIS_PENDING', 'ANALYZED', 'AI_FAILED', 'QUALIFIED', 'DEEP_ANALYSIS_PENDING', 'DEEP_ANALYZED', 'CONTACT_PENDING', 'CONTACT_READY', 'REJECTED', 'ARCHIVED')",
            name="ck_jobs_joblifecyclestatus",
        ),
        sa.CheckConstraint(
            "contact_status IN ('GMAIL_READY', 'PLATFORM_ONLY', 'REJECTED')",
            name="ck_jobs_contactstatus",
        ),
        sa.ForeignKeyConstraint(
            ["merged_into_job_id"],
            ["jobs.id"],
            name="fk_jobs_merged_into_job_id_jobs",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["primary_source_id"],
            ["sources.id"],
            name="fk_jobs_primary_source_id_sources",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_jobs"),
        sa.UniqueConstraint("dedupe_fingerprint", name="uq_jobs_dedupe_fingerprint"),
    )
    op.create_index(
        "ix_jobs_geo_engagement_remote",
        "jobs",
        ["country_code", "engagement_type", "remote_status"],
        unique=False,
    )
    op.create_index(
        "ix_jobs_lifecycle_created",
        "jobs",
        ["lifecycle_status", "created_at"],
        unique=False,
    )
    op.create_index("ix_jobs_merged_into_job_id", "jobs", ["merged_into_job_id"], unique=False)
    op.create_index("ix_jobs_primary_source_id", "jobs", ["primary_source_id"], unique=False)
    op.create_index(
        "uq_jobs_primary_source_external_id",
        "jobs",
        ["primary_source_id", "external_id"],
        unique=True,
        postgresql_where=sa.text("external_id IS NOT NULL"),
        sqlite_where=sa.text("external_id IS NOT NULL"),
    )

    op.create_table(
        "job_evidence",
        sa.Column("job_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("raw_record_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("evidence_type", sa.String(length=64), nullable=False),
        sa.Column("field_name", sa.String(length=128), nullable=False),
        sa.Column("quoted_text", sa.Text(), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "confidence",
            sa.Numeric(precision=4, scale=3),
            server_default="1.000",
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "confidence >= 0 AND confidence <= 1",
            name="ck_job_evidence_confidence_range",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.id"],
            name="fk_job_evidence_job_id_jobs",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["raw_record_id"],
            ["raw_records.id"],
            name="fk_job_evidence_raw_record_id_raw_records",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_job_evidence"),
    )
    op.create_index("ix_job_evidence_job_id", "job_evidence", ["job_id"], unique=False)
    op.create_index(
        "ix_job_evidence_job_type",
        "job_evidence",
        ["job_id", "evidence_type"],
        unique=False,
    )
    op.create_index(
        "ix_job_evidence_raw_record_id",
        "job_evidence",
        ["raw_record_id"],
        unique=False,
    )

    op.create_table(
        "job_analysis",
        sa.Column("job_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "analysis_kind",
            sa.String(length=32),
            server_default="INITIAL_BATCH",
            nullable=False,
        ),
        sa.Column("analysis_version", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("prompt_version", sa.String(length=64), nullable=False),
        sa.Column("schema_version", sa.String(length=64), nullable=False),
        sa.Column("input_hash", sa.String(length=128), nullable=False),
        sa.Column("provider_request_id", sa.String(length=255), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("retry_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("validation_errors_json", JSONType, nullable=True),
        sa.Column(
            "result_json",
            JSONType,
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "confidence",
            sa.Numeric(precision=4, scale=3),
            server_default="0.000",
            nullable=False,
        ),
        sa.Column("status", sa.String(length=32), server_default="COMPLETED", nullable=False),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "confidence >= 0 AND confidence <= 1",
            name="ck_job_analysis_confidence_range",
        ),
        sa.CheckConstraint(
            "latency_ms IS NULL OR latency_ms >= 0",
            name="ck_job_analysis_latency_non_negative",
        ),
        sa.CheckConstraint(
            "input_tokens IS NULL OR input_tokens >= 0",
            name="ck_job_analysis_input_tokens_non_negative",
        ),
        sa.CheckConstraint(
            "output_tokens IS NULL OR output_tokens >= 0",
            name="ck_job_analysis_output_tokens_non_negative",
        ),
        sa.CheckConstraint(
            "retry_count >= 0",
            name="ck_job_analysis_retry_count_non_negative",
        ),
        sa.CheckConstraint(
            "analysis_kind IN ('INITIAL_BATCH', 'DEEP_ANALYSIS')",
            name="ck_job_analysis_analysiskind",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.id"],
            name="fk_job_analysis_job_id_jobs",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_job_analysis"),
    )
    op.create_index("ix_job_analysis_job_id", "job_analysis", ["job_id"], unique=False)
    op.create_index(
        "ix_job_analysis_job_kind_created",
        "job_analysis",
        ["job_id", "analysis_kind", "created_at"],
        unique=False,
    )

    op.create_table(
        "job_scores",
        sa.Column("job_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("score_version", sa.String(length=64), nullable=False),
        sa.Column("total_score", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("skill_fit_score", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("scope_score", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("demand_score", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("budget_score", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("contact_score", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("delivery_fit_score", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("disposition", sa.String(length=32), nullable=False),
        sa.Column(
            "is_manual_override",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column("override_reason", sa.Text(), nullable=True),
        sa.Column("overridden_by", sa.String(length=255), nullable=True),
        sa.Column(
            "reason_json",
            JSONType,
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "total_score >= 0 AND total_score <= 100",
            name="ck_job_scores_total_score_range",
        ),
        sa.CheckConstraint(
            "skill_fit_score >= 0",
            name="ck_job_scores_skill_fit_score_non_negative",
        ),
        sa.CheckConstraint("scope_score >= 0", name="ck_job_scores_scope_score_non_negative"),
        sa.CheckConstraint("demand_score >= 0", name="ck_job_scores_demand_score_non_negative"),
        sa.CheckConstraint("budget_score >= 0", name="ck_job_scores_budget_score_non_negative"),
        sa.CheckConstraint(
            "contact_score >= 0",
            name="ck_job_scores_contact_score_non_negative",
        ),
        sa.CheckConstraint(
            "delivery_fit_score >= 0",
            name="ck_job_scores_delivery_fit_score_non_negative",
        ),
        sa.CheckConstraint(
            "disposition IN ('PRIORITY', 'REVIEW', 'REJECT')",
            name="ck_job_scores_disposition",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.id"],
            name="fk_job_scores_job_id_jobs",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_job_scores"),
    )
    op.create_index(
        "ix_job_scores_disposition_total",
        "job_scores",
        ["disposition", "total_score"],
        unique=False,
    )
    op.create_index(
        "ix_job_scores_job_created",
        "job_scores",
        ["job_id", "created_at"],
        unique=False,
    )
    op.create_index("ix_job_scores_job_id", "job_scores", ["job_id"], unique=False)

    op.create_table(
        "priority_queue_items",
        sa.Column("job_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("priority_rank", sa.Integer(), nullable=False),
        sa.Column("score_snapshot", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column(
            "evidence_confidence",
            sa.Numeric(precision=4, scale=3),
            server_default="0.000",
            nullable=False,
        ),
        sa.Column("freshness_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=32), server_default="QUEUED", nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "priority_rank >= 1",
            name="ck_priority_queue_items_priority_rank_positive",
        ),
        sa.CheckConstraint(
            "score_snapshot >= 0",
            name="ck_priority_queue_items_score_snapshot_non_negative",
        ),
        sa.CheckConstraint(
            "evidence_confidence >= 0 AND evidence_confidence <= 1",
            name="ck_priority_queue_items_evidence_confidence_range",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.id"],
            name="fk_priority_queue_items_job_id_jobs",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_priority_queue_items"),
        sa.UniqueConstraint("job_id", name="uq_priority_queue_items_job_id"),
    )
    op.create_index(
        "ix_priority_queue_status_rank",
        "priority_queue_items",
        ["status", "priority_rank"],
        unique=False,
    )

    op.create_table(
        "job_notes",
        sa.Column("job_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("author", sa.String(length=255), nullable=False),
        sa.Column("note_text", sa.Text(), nullable=False),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.id"],
            name="fk_job_notes_job_id_jobs",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_job_notes"),
    )
    op.create_index("ix_job_notes_job_created", "job_notes", ["job_id", "created_at"], unique=False)
    op.create_index("ix_job_notes_job_id", "job_notes", ["job_id"], unique=False)

    op.create_table(
        "contacts",
        sa.Column("job_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("email_address", sa.String(length=320), nullable=True),
        sa.Column("email_normalized", sa.String(length=320), nullable=True),
        sa.Column("contact_name", sa.String(length=255), nullable=True),
        sa.Column("contact_role", sa.String(length=255), nullable=True),
        sa.Column("contact_type", sa.String(length=32), nullable=True),
        sa.Column("contact_status", sa.String(length=32), nullable=False),
        sa.Column("evidence_url", sa.Text(), nullable=True),
        sa.Column("evidence_text", sa.Text(), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verification_method", sa.String(length=64), nullable=True),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(contact_status != 'GMAIL_READY') OR (email_address IS NOT NULL AND (evidence_text IS NOT NULL OR evidence_url IS NOT NULL))",
            name="ck_contacts_gmail_ready_requires_email_and_evidence",
        ),
        sa.CheckConstraint(
            "contact_status IN ('GMAIL_READY', 'PLATFORM_ONLY', 'REJECTED')",
            name="ck_contacts_contactstatus",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.id"],
            name="fk_contacts_job_id_jobs",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_contacts"),
    )
    op.create_index(
        "ix_contacts_email_normalized",
        "contacts",
        ["email_normalized"],
        unique=False,
    )
    op.create_index("ix_contacts_job_id", "contacts", ["job_id"], unique=False)
    op.create_index(
        "ix_contacts_job_status",
        "contacts",
        ["job_id", "contact_status"],
        unique=False,
    )

    op.create_table(
        "outreach_messages",
        sa.Column("job_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("contact_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=32), server_default="gmail", nullable=False),
        sa.Column("language", sa.String(length=10), server_default="en", nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("body_text", sa.Text(), nullable=False),
        sa.Column("draft_status", sa.String(length=32), server_default="DRAFT", nullable=False),
        sa.Column(
            "sending_mode_at_creation",
            sa.String(length=32),
            server_default="SHADOW",
            nullable=False,
        ),
        sa.Column(
            "approval_status",
            sa.String(length=32),
            server_default="PENDING",
            nullable=False,
        ),
        sa.Column("approval_version_hash", sa.String(length=128), nullable=True),
        sa.Column("approved_by", sa.String(length=255), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("provider_message_id", sa.String(length=255), nullable=True),
        sa.Column("provider_thread_id", sa.String(length=255), nullable=True),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("reply_status", sa.String(length=32), server_default="NONE", nullable=False),
        sa.Column("follow_up_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("next_follow_up_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "evidence_ids_json",
            JSONType,
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("template_version", sa.String(length=64), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "follow_up_count >= 0",
            name="ck_outreach_messages_follow_up_count_non_negative",
        ),
        sa.CheckConstraint(
            "draft_status IN ('DRAFT', 'PENDING_APPROVAL', 'APPROVED', 'SENT', 'FAILED', 'CANCELLED')",
            name="ck_outreach_messages_draftstatus",
        ),
        sa.CheckConstraint(
            "sending_mode_at_creation IN ('SHADOW', 'APPROVAL', 'CONTROLLED_AUTO')",
            name="ck_outreach_messages_outreachmode",
        ),
        sa.CheckConstraint(
            "reply_status IN ('NONE', 'REPLIED', 'POSITIVE', 'NEGATIVE', 'OPT_OUT')",
            name="ck_outreach_messages_replystatus",
        ),
        sa.ForeignKeyConstraint(
            ["contact_id"],
            ["contacts.id"],
            name="fk_outreach_messages_contact_id_contacts",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.id"],
            name="fk_outreach_messages_job_id_jobs",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_outreach_messages"),
        sa.UniqueConstraint("idempotency_key", name="uq_outreach_messages_idempotency_key"),
    )
    op.create_index(
        "ix_outreach_messages_contact_id",
        "outreach_messages",
        ["contact_id"],
        unique=False,
    )
    op.create_index(
        "ix_outreach_messages_draft_status_sent_at",
        "outreach_messages",
        ["draft_status", "sent_at"],
        unique=False,
    )
    op.create_index(
        "ix_outreach_messages_job_id",
        "outreach_messages",
        ["job_id"],
        unique=False,
    )
    op.create_index(
        "ix_outreach_messages_provider_message_id",
        "outreach_messages",
        ["provider_message_id"],
        unique=False,
    )
    op.create_index(
        "ix_outreach_messages_provider_thread_id",
        "outreach_messages",
        ["provider_thread_id"],
        unique=False,
    )


def downgrade() -> None:
    """Drop all 16 domain tables in reverse dependency order."""
    op.drop_index("ix_outreach_messages_provider_thread_id", table_name="outreach_messages")
    op.drop_index("ix_outreach_messages_provider_message_id", table_name="outreach_messages")
    op.drop_index("ix_outreach_messages_job_id", table_name="outreach_messages")
    op.drop_index("ix_outreach_messages_draft_status_sent_at", table_name="outreach_messages")
    op.drop_index("ix_outreach_messages_contact_id", table_name="outreach_messages")
    op.drop_table("outreach_messages")

    op.drop_index("ix_contacts_job_status", table_name="contacts")
    op.drop_index("ix_contacts_job_id", table_name="contacts")
    op.drop_index("ix_contacts_email_normalized", table_name="contacts")
    op.drop_table("contacts")

    op.drop_index("ix_job_notes_job_id", table_name="job_notes")
    op.drop_index("ix_job_notes_job_created", table_name="job_notes")
    op.drop_table("job_notes")

    op.drop_index("ix_priority_queue_status_rank", table_name="priority_queue_items")
    op.drop_table("priority_queue_items")

    op.drop_index("ix_job_scores_job_id", table_name="job_scores")
    op.drop_index("ix_job_scores_job_created", table_name="job_scores")
    op.drop_index("ix_job_scores_disposition_total", table_name="job_scores")
    op.drop_table("job_scores")

    op.drop_index("ix_job_analysis_job_kind_created", table_name="job_analysis")
    op.drop_index("ix_job_analysis_job_id", table_name="job_analysis")
    op.drop_table("job_analysis")

    op.drop_index("ix_job_evidence_raw_record_id", table_name="job_evidence")
    op.drop_index("ix_job_evidence_job_type", table_name="job_evidence")
    op.drop_index("ix_job_evidence_job_id", table_name="job_evidence")
    op.drop_table("job_evidence")

    op.drop_index("uq_jobs_primary_source_external_id", table_name="jobs")
    op.drop_index("ix_jobs_primary_source_id", table_name="jobs")
    op.drop_index("ix_jobs_merged_into_job_id", table_name="jobs")
    op.drop_index("ix_jobs_lifecycle_created", table_name="jobs")
    op.drop_index("ix_jobs_geo_engagement_remote", table_name="jobs")
    op.drop_table("jobs")

    op.drop_index("uq_raw_records_source_external_id", table_name="raw_records")
    op.drop_index("ix_raw_records_source_run_id", table_name="raw_records")
    op.drop_index("ix_raw_records_source_retrieved", table_name="raw_records")
    op.drop_index("ix_raw_records_source_id", table_name="raw_records")
    op.drop_index("ix_raw_records_retention_expires_at", table_name="raw_records")
    op.drop_index("ix_raw_records_content_hash", table_name="raw_records")
    op.drop_table("raw_records")

    op.drop_index("ix_source_runs_source_started", table_name="source_runs")
    op.drop_index("ix_source_runs_source_id", table_name="source_runs")
    op.drop_table("source_runs")

    op.drop_index("ix_dlq_items_status_created", table_name="dlq_items")
    op.drop_index("ix_dlq_items_idempotency_key", table_name="dlq_items")
    op.drop_index("ix_dlq_items_entity", table_name="dlq_items")
    op.drop_table("dlq_items")

    op.drop_table("system_settings")

    op.drop_index("ix_audit_events_entity", table_name="audit_events")
    op.drop_index("ix_audit_events_created_at", table_name="audit_events")
    op.drop_index("ix_audit_events_correlation_id", table_name="audit_events")
    op.drop_table("audit_events")

    op.drop_index("uq_suppression_active_email_normalized", table_name="suppression_entries")
    op.drop_index("ix_suppression_entries_domain_active", table_name="suppression_entries")
    op.drop_index("ix_suppression_entries_domain", table_name="suppression_entries")
    op.drop_table("suppression_entries")

    op.drop_table("capabilities")

    op.drop_index("ix_sources_enabled_next_scan_policy", table_name="sources")
    op.drop_index("ix_sources_name", table_name="sources")
    op.drop_table("sources")
