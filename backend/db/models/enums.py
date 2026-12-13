"""Canonical uppercase string enums for the IT Freelance Job Hunter domain."""

from __future__ import annotations

from enum import Enum


class PolicyStatus(str, Enum):
    """Source onboarding and compliance policy states."""

    PENDING_REVIEW = "PENDING_REVIEW"
    APPROVED = "APPROVED"
    BLOCKED = "BLOCKED"
    REVIEW_DUE = "REVIEW_DUE"


class AccessMethod(str, Enum):
    """Permitted collection access methods for a job source."""

    OFFICIAL_API = "OFFICIAL_API"
    RSS = "RSS"
    PUBLIC_WEB = "PUBLIC_WEB"
    MANUAL_IMPORT = "MANUAL_IMPORT"


class SourceType(str, Enum):
    """Categorization of external job sources."""

    MARKETPLACE = "MARKETPLACE"
    JOB_BOARD = "JOB_BOARD"
    COMMUNITY = "COMMUNITY"
    COMPANY_SITE = "COMPANY_SITE"
    RFP = "RFP"


class SourceHealthStatus(str, Enum):
    """Operational health status of a registered source."""

    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    FAILED = "FAILED"
    PAUSED = "PAUSED"


class DemandType(str, Enum):
    """Classification of opportunity demand signal."""

    ACTIVE = "ACTIVE"
    POTENTIAL = "POTENTIAL"
    UNKNOWN = "UNKNOWN"


class RemoteStatus(str, Enum):
    """Work location mode."""

    REMOTE = "REMOTE"
    HYBRID = "HYBRID"
    ONSITE = "ONSITE"
    UNKNOWN = "UNKNOWN"


class EngagementType(str, Enum):
    """Engagement arrangement classification."""

    FREELANCE = "FREELANCE"
    CONTRACT = "CONTRACT"
    PROJECT = "PROJECT"
    PART_TIME = "PART_TIME"
    FULL_TIME = "FULL_TIME"
    UNKNOWN = "UNKNOWN"


class BudgetStatus(str, Enum):
    """Explicit budget transparency status."""

    KNOWN = "KNOWN"
    UNKNOWN = "UNKNOWN"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class HiringStatus(str, Enum):
    """Observed hiring/listing availability state."""

    OPEN = "OPEN"
    CLOSED = "CLOSED"
    FILLED = "FILLED"
    AWARDED = "AWARDED"
    DELISTED = "DELISTED"
    UNKNOWN = "UNKNOWN"


class JobLifecycleStatus(str, Enum):
    """12-state job processing lifecycle."""

    DISCOVERED = "DISCOVERED"
    PREFILTERED = "PREFILTERED"
    ANALYSIS_PENDING = "ANALYSIS_PENDING"
    ANALYZED = "ANALYZED"
    AI_FAILED = "AI_FAILED"
    QUALIFIED = "QUALIFIED"
    DEEP_ANALYSIS_PENDING = "DEEP_ANALYSIS_PENDING"
    DEEP_ANALYZED = "DEEP_ANALYZED"
    CONTACT_PENDING = "CONTACT_PENDING"
    CONTACT_READY = "CONTACT_READY"
    REJECTED = "REJECTED"
    ARCHIVED = "ARCHIVED"


class Disposition(str, Enum):
    """Deterministic scoring disposition bands."""

    PRIORITY = "PRIORITY"
    REVIEW = "REVIEW"
    REJECT = "REJECT"


class CapabilityLevel(str, Enum):
    """Versioned operator capability levels."""

    L1_PROVEN = "L1_PROVEN"
    L2_AI_ASSISTED = "L2_AI_ASSISTED"
    L3_EXPERIMENTAL = "L3_EXPERIMENTAL"
    L4_OUT_OF_SCOPE = "L4_OUT_OF_SCOPE"


class ContactStatus(str, Enum):
    """Permitted outreach route status for a contact."""

    GMAIL_READY = "GMAIL_READY"
    PLATFORM_ONLY = "PLATFORM_ONLY"
    REJECTED = "REJECTED"


class DraftStatus(str, Enum):
    """Lifecycle states of an outreach message draft."""

    DRAFT = "DRAFT"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    SENT = "SENT"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class ReplyStatus(str, Enum):
    """Thread reply classification states."""

    NONE = "NONE"
    REPLIED = "REPLIED"
    POSITIVE = "POSITIVE"
    NEGATIVE = "NEGATIVE"
    OPT_OUT = "OPT_OUT"


class OutreachMode(str, Enum):
    """Global email sending mode (starts strictly in SHADOW)."""

    SHADOW = "SHADOW"
    APPROVAL = "APPROVAL"
    CONTROLLED_AUTO = "CONTROLLED_AUTO"


class AnalysisKind(str, Enum):
    """Distinguishes initial batched extraction from quota-gated deep analysis."""

    INITIAL_BATCH = "INITIAL_BATCH"
    DEEP_ANALYSIS = "DEEP_ANALYSIS"


__all__ = [
    "AccessMethod",
    "AnalysisKind",
    "BudgetStatus",
    "CapabilityLevel",
    "ContactStatus",
    "DemandType",
    "Disposition",
    "DraftStatus",
    "EngagementType",
    "HiringStatus",
    "JobLifecycleStatus",
    "OutreachMode",
    "PolicyStatus",
    "RemoteStatus",
    "ReplyStatus",
    "SourceHealthStatus",
    "SourceType",
]
