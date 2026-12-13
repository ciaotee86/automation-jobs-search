"""Audit logging domain service."""

from backend.modules.audit.service import AuditService, record_audit_event

__all__ = ["AuditService", "record_audit_event"]
