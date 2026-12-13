"""Evidence-backed contact discovery, validation, and suppression modules."""

from backend.modules.contacts.extractor import (
    ExtractedEmailEvidence,
    classify_contact_type,
    extract_emails_from_text,
    extract_evidence_backed_emails,
    verify_email_is_evidence_backed,
)
from backend.modules.contacts.service import ContactService
from backend.modules.contacts.suppression import (
    SuppressionService,
    extract_email_domain,
    normalize_domain,
    normalize_email,
)
from backend.modules.contacts.validator import (
    EmailValidationResult,
    MxResolver,
    default_mx_resolver,
    validate_email_syntax,
    validate_email_syntax_and_mx,
)

__all__ = [
    "ContactService",
    "EmailValidationResult",
    "ExtractedEmailEvidence",
    "MxResolver",
    "SuppressionService",
    "classify_contact_type",
    "default_mx_resolver",
    "extract_email_domain",
    "extract_emails_from_text",
    "extract_evidence_backed_emails",
    "normalize_domain",
    "normalize_email",
    "validate_email_syntax",
    "validate_email_syntax_and_mx",
    "verify_email_is_evidence_backed",
]
