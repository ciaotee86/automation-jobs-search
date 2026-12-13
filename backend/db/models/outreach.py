"""Contact discovery, Gmail outreach messages, and suppression list ORM models."""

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
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.db.base import Base, JSONType, TimestampMixin, UUIDPrimaryKeyMixin, str_enum
from backend.db.models.enums import ContactStatus, DraftStatus, OutreachMode, ReplyStatus

if TYPE_CHECKING:
    from backend.db.models.job import Job


class Contact(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Evidence-backed contact record associated with a job opportunity."""

    __tablename__ = "contacts"
    __table_args__ = (
        CheckConstraint(
            "(contact_status != 'GMAIL_READY') OR (email_address IS NOT NULL AND (evidence_text IS NOT NULL OR evidence_url IS NOT NULL))",
            name="gmail_ready_requires_email_and_evidence",
        ),
        Index("ix_contacts_job_status", "job_id", "contact_status"),
    )

    job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    email_address: Mapped[str | None] = mapped_column(String(320), nullable=True)
    email_normalized: Mapped[str | None] = mapped_column(
        String(320), nullable=True, index=True
    )
    contact_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    contact_role: Mapped[str | None] = mapped_column(String(255), nullable=True)
    contact_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    contact_status: Mapped[ContactStatus] = mapped_column(
        str_enum(ContactStatus, length=32),
        nullable=False,
    )
    evidence_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    verification_method: Mapped[str | None] = mapped_column(String(64), nullable=True)

    job: Mapped[Job] = relationship(back_populates="contacts")
    outreach_messages: Mapped[list[OutreachMessage]] = relationship(
        back_populates="contact"
    )


class OutreachMessage(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Outreach draft, approval state, Gmail send record, and reply tracking."""

    __tablename__ = "outreach_messages"
    __table_args__ = (
        CheckConstraint("follow_up_count >= 0", name="follow_up_count_non_negative"),
        Index("ix_outreach_messages_draft_status_sent_at", "draft_status", "sent_at"),
    )

    job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    contact_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("contacts.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    provider: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="gmail",
        server_default="gmail",
    )
    language: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
        default="en",
        server_default="en",
    )
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    body_text: Mapped[str] = mapped_column(Text, nullable=False)
    draft_status: Mapped[DraftStatus] = mapped_column(
        str_enum(DraftStatus, length=32),
        nullable=False,
        default=DraftStatus.DRAFT,
        server_default=DraftStatus.DRAFT.value,
    )
    sending_mode_at_creation: Mapped[OutreachMode] = mapped_column(
        str_enum(OutreachMode, length=32),
        nullable=False,
        default=OutreachMode.SHADOW,
        server_default=OutreachMode.SHADOW.value,
    )
    approval_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="PENDING",
        server_default="PENDING",
    )
    approval_version_hash: Mapped[str | None] = mapped_column(
        String(128), nullable=True
    )
    approved_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    provider_message_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True, index=True
    )
    provider_thread_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True, index=True
    )
    idempotency_key: Mapped[str | None] = mapped_column(
        String(255), nullable=True, unique=True
    )
    reply_status: Mapped[ReplyStatus] = mapped_column(
        str_enum(ReplyStatus, length=32),
        nullable=False,
        default=ReplyStatus.NONE,
        server_default=ReplyStatus.NONE.value,
    )
    follow_up_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    next_follow_up_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    evidence_ids_json: Mapped[list[Any]] = mapped_column(
        JSONType,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    template_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    job: Mapped[Job] = relationship(back_populates="outreach_messages")
    contact: Mapped[Contact] = relationship(back_populates="outreach_messages")


class SuppressionEntry(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Central opt-out and do-not-contact suppression list checked before every send."""

    __tablename__ = "suppression_entries"
    __table_args__ = (
        Index(
            "uq_suppression_active_email_normalized",
            "email_normalized",
            unique=True,
            postgresql_where=text("active IS TRUE"),
            sqlite_where=text("active = 1"),
        ),
        Index("ix_suppression_entries_domain_active", "domain", "active"),
    )

    email_normalized: Mapped[str | None] = mapped_column(String(320), nullable=True)
    domain: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(128), nullable=False)
    active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
    )
