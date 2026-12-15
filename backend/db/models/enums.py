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
    AUTHORIZED_ALERT = "AUTHORIZED_ALERT"
    PUBLIC_WEB_APPROVED = "PUBLIC_WEB_APPROVED"
    MOCK_FIXTURE = "MOCK_FIXTURE"


class SourceType(str, Enum):
    """Categorization of external job sources."""

    MARKETPLACE = "MARKETPLACE"
    JOB_BOARD = "JOB_BOARD"
    COMMUNITY = "COMMUNITY"
    COMPANY_SITE = "COMPANY_SITE"
    RFP = "RFP"
    PROJECT_MARKETPLACE = "PROJECT_MARKETPLACE"
    SHORT_TERM_CONTRACT_BOARD = "SHORT_TERM_CONTRACT_BOARD"
    RFP_RFQ = "RFP_RFQ"
    COMPANY_PROJECT_PAGE = "COMPANY_PROJECT_PAGE"
    OTHER = "OTHER"


class SourceFitStatus(str, Enum):
    """Observed opportunity fit quality of a registered source."""

    UNKNOWN = "UNKNOWN"
    HIGH_FIT = "HIGH_FIT"
    LOW_FIT = "LOW_FIT"
    EMPLOYMENT_HEAVY = "EMPLOYMENT_HEAVY"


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


class EngagementModel(str, Enum):
    """Independent v2 engagement model dimension."""

    FREELANCE_PROJECT = "FREELANCE_PROJECT"
    FREELANCE_CONTRACT = "FREELANCE_CONTRACT"
    EMPLOYEE = "EMPLOYEE"
    UNKNOWN = "UNKNOWN"


class EmploymentTerm(str, Enum):
    """Independent v2 engagement/employment term dimension."""

    ONE_OFF = "ONE_OFF"
    SHORT_TERM = "SHORT_TERM"
    ONGOING = "ONGOING"
    PERMANENT = "PERMANENT"
    UNKNOWN = "UNKNOWN"


class DeliveryMode(str, Enum):
    """Independent v2 work delivery mode dimension."""

    REMOTE = "REMOTE"
    ONSITE = "ONSITE"
    HYBRID = "HYBRID"
    UNKNOWN = "UNKNOWN"


class ScopeType(str, Enum):
    """Independent v2 work scope boundary dimension."""

    DEFINED_DELIVERABLES = "DEFINED_DELIVERABLES"
    ONGOING_RESPONSIBILITIES = "ONGOING_RESPONSIBILITIES"
    MIXED = "MIXED"
    UNKNOWN = "UNKNOWN"


class DurationBucket(str, Enum):
    """Independent v2 engagement duration bucket dimension."""

    MICRO_1_5_DAYS = "MICRO_1_5_DAYS"
    SHORT_1_8_WEEKS = "SHORT_1_8_WEEKS"
    OVER_8_WEEKS = "OVER_8_WEEKS"
    UNKNOWN = "UNKNOWN"


class EligibilityStatus(str, Enum):
    """Deterministic v2 eligibility gate status."""

    ELIGIBLE = "ELIGIBLE"
    REVIEW = "REVIEW"
    REJECT = "REJECT"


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
    "DeliveryMode",
    "DemandType",
    "Disposition",
    "DraftStatus",
    "DurationBucket",
    "EligibilityStatus",
    "EmploymentTerm",
    "EngagementModel",
    "EngagementType",
    "HiringStatus",
    "JobLifecycleStatus",
    "OutreachMode",
    "PolicyStatus",
    "RemoteStatus",
    "ReplyStatus",
    "ScopeType",
    "SourceFitStatus",
    "SourceHealthStatus",
    "SourceType",
]
