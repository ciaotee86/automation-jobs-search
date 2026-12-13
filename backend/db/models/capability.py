"""Versioned capability matrix ORM model."""

from __future__ import annotations

from sqlalchemy import Boolean, String, Text, UniqueConstraint, true
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, str_enum
from backend.db.models.enums import CapabilityLevel


class Capability(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Versioned service catalog and operator capability entry (L1..L4)."""

    __tablename__ = "capabilities"
    __table_args__ = (
        UniqueConstraint(
            "service_group",
            "capability_name",
            "version",
            name="uq_capabilities_group_name_version",
        ),
    )

    service_group: Mapped[str] = mapped_column(String(128), nullable=False)
    capability_name: Mapped[str] = mapped_column(String(255), nullable=False)
    level: Mapped[CapabilityLevel] = mapped_column(
        str_enum(CapabilityLevel, length=32),
        nullable=False,
    )
    evidence_description: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
        server_default="",
    )
    limitations: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
        server_default="",
    )
    active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
    )
    version: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="v1",
        server_default="v1",
    )
