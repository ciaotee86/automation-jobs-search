"""Add v2 freelance taxonomy columns, constraints, and source fit metadata.

Revision ID: 0003_freelance_taxonomy_v2
Revises: 0002_source_consecutive_failures
Create Date: 2026-12-15
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_freelance_taxonomy_v2"
down_revision: str | Sequence[str] | None = "0002_source_consecutive_failures"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONType = sa.JSON().with_variant(
    postgresql.JSONB(astext_type=sa.Text()),
    "postgresql",
)

_SOURCE_TYPE_V1_CHECK = (
    "source_type IN ('MARKETPLACE', 'JOB_BOARD', 'COMMUNITY', 'COMPANY_SITE', 'RFP')"
)
_SOURCE_TYPE_V2_CHECK = (
    "source_type IN ('MARKETPLACE', 'JOB_BOARD', 'COMMUNITY', 'COMPANY_SITE', 'RFP', "
    "'PROJECT_MARKETPLACE', 'SHORT_TERM_CONTRACT_BOARD', 'RFP_RFQ', "
    "'COMPANY_PROJECT_PAGE', 'OTHER')"
)

_ACCESS_METHOD_V1_CHECK = (
    "access_method IN ('OFFICIAL_API', 'RSS', 'PUBLIC_WEB', 'MANUAL_IMPORT')"
)
_ACCESS_METHOD_V2_CHECK = (
    "access_method IN ('OFFICIAL_API', 'RSS', 'PUBLIC_WEB', 'MANUAL_IMPORT', "
    "'AUTHORIZED_ALERT', 'PUBLIC_WEB_APPROVED', 'MOCK_FIXTURE')"
)

_JOB_CHECK_CONSTRAINTS: tuple[tuple[str, str], ...] = (
    (
        "ck_jobs_engagementmodel",
        "engagement_model IN ('FREELANCE_PROJECT', 'FREELANCE_CONTRACT', 'EMPLOYEE', 'UNKNOWN')",
    ),
    (
        "ck_jobs_employmentterm",
        "employment_term IN ('ONE_OFF', 'SHORT_TERM', 'ONGOING', 'PERMANENT', 'UNKNOWN')",
    ),
    (
        "ck_jobs_deliverymode",
        "delivery_mode IN ('REMOTE', 'ONSITE', 'HYBRID', 'UNKNOWN')",
    ),
    (
        "ck_jobs_scopetype",
        "scope_type IN ('DEFINED_DELIVERABLES', 'ONGOING_RESPONSIBILITIES', 'MIXED', 'UNKNOWN')",
    ),
    (
        "ck_jobs_durationbucket",
        "duration_bucket IN ('MICRO_1_5_DAYS', 'SHORT_1_8_WEEKS', 'OVER_8_WEEKS', 'UNKNOWN')",
    ),
    (
        "ck_jobs_eligibilitystatus",
        "eligibility_status IN ('ELIGIBLE', 'REVIEW', 'REJECT')",
    ),
    (
        "ck_jobs_classification_confidence_range",
        "classification_confidence IS NULL OR (classification_confidence >= 0 AND classification_confidence <= 1)",
    ),
)


def upgrade() -> None:
    """Apply additive v2 taxonomy columns, superset checks, and indexes."""
    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.add_column(sa.Column("engagement_model", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("employment_term", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("delivery_mode", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("scope_type", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("duration_bucket", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("eligibility_status", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("eligibility_reason_codes_json", JSONType, nullable=True))
        batch_op.add_column(
            sa.Column(
                "classification_confidence",
                sa.Numeric(precision=4, scale=3),
                nullable=True,
            )
        )
        batch_op.add_column(sa.Column("classification_reason", sa.Text(), nullable=True))

        for name, condition in _JOB_CHECK_CONSTRAINTS:
            batch_op.create_check_constraint(name, condition)

        batch_op.create_index(
            "ix_jobs_v2_taxonomy",
            ["engagement_model", "delivery_mode", "eligibility_status"],
            unique=False,
        )

    with op.batch_alter_table("sources", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "source_fit_status",
                sa.String(length=32),
                server_default="UNKNOWN",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "target_markets_json",
                JSONType,
                server_default=sa.text("'[]'"),
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "languages_json",
                JSONType,
                server_default=sa.text("'[]'"),
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "project_types_json",
                JSONType,
                server_default=sa.text("'[]'"),
                nullable=False,
            )
        )
        batch_op.create_check_constraint(
            "ck_sources_sourcefitstatus",
            "source_fit_status IN ('UNKNOWN', 'HIGH_FIT', 'LOW_FIT', 'EMPLOYMENT_HEAVY')",
        )
        batch_op.drop_constraint("ck_sources_sourcetype", type_="check")
        batch_op.create_check_constraint("ck_sources_sourcetype", _SOURCE_TYPE_V2_CHECK)
        batch_op.drop_constraint("ck_sources_accessmethod", type_="check")
        batch_op.create_check_constraint("ck_sources_accessmethod", _ACCESS_METHOD_V2_CHECK)


def downgrade() -> None:
    """Revert v2 taxonomy columns, superset checks, and indexes."""
    with op.batch_alter_table("sources", schema=None) as batch_op:
        batch_op.drop_constraint("ck_sources_accessmethod", type_="check")
        batch_op.create_check_constraint("ck_sources_accessmethod", _ACCESS_METHOD_V1_CHECK)
        batch_op.drop_constraint("ck_sources_sourcetype", type_="check")
        batch_op.create_check_constraint("ck_sources_sourcetype", _SOURCE_TYPE_V1_CHECK)
        batch_op.drop_constraint("ck_sources_sourcefitstatus", type_="check")
        batch_op.drop_column("project_types_json")
        batch_op.drop_column("languages_json")
        batch_op.drop_column("target_markets_json")
        batch_op.drop_column("source_fit_status")

    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.drop_index("ix_jobs_v2_taxonomy")
        for name, _ in reversed(_JOB_CHECK_CONSTRAINTS):
            batch_op.drop_constraint(name, type_="check")
        batch_op.drop_column("classification_reason")
        batch_op.drop_column("classification_confidence")
        batch_op.drop_column("eligibility_reason_codes_json")
        batch_op.drop_column("eligibility_status")
        batch_op.drop_column("duration_bucket")
        batch_op.drop_column("scope_type")
        batch_op.drop_column("delivery_mode")
        batch_op.drop_column("employment_term")
        batch_op.drop_column("engagement_model")
