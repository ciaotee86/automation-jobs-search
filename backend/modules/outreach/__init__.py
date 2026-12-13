"""Outreach drafting, fail-closed policy gate, send orchestration, and reply sync."""

from backend.modules.outreach.drafter import (
    OUTREACH_DRAFT_PROMPT_VERSION,
    OUTREACH_DRAFT_SCHEMA_VERSION,
    DraftGenerationResult,
    OutreachDrafter,
    OutreachDraftOutput,
    find_forbidden_draft_claims,
    resolve_outreach_mode,
)
from backend.modules.outreach.policy_gate import (
    GateCheckResult,
    OutreachPolicyGate,
    PolicyGateEvaluation,
    compute_approval_version_hash,
)
from backend.modules.outreach.reply_sync import (
    ReplySyncService,
    ReplySyncSummary,
    classify_reply_text,
)
from backend.modules.outreach.service import OutreachService

__all__ = [
    "OUTREACH_DRAFT_PROMPT_VERSION",
    "OUTREACH_DRAFT_SCHEMA_VERSION",
    "DraftGenerationResult",
    "GateCheckResult",
    "OutreachDraftOutput",
    "OutreachDrafter",
    "OutreachPolicyGate",
    "OutreachService",
    "PolicyGateEvaluation",
    "ReplySyncService",
    "ReplySyncSummary",
    "classify_reply_text",
    "compute_approval_version_hash",
    "find_forbidden_draft_claims",
    "resolve_outreach_mode",
]
