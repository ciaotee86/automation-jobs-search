"""Source compliance policy state machine and Upwork exclusion gate."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import PolicyViolationError, ValidationFailedError
from backend.core.logging import redact_secrets
from backend.db.base import utc_now
from backend.db.models import Source
from backend.db.models.enums import PolicyStatus, SourceHealthStatus
from backend.integrations.source_adapters.ssrf import validate_outbound_url_strict
from backend.modules.audit.service import record_audit_event
from backend.modules.sources.schemas import SourceData

_UPWORK_NAME_RE = re.compile(r"upwork", re.IGNORECASE)


def is_upwork_source(*, name: str | None = None, base_url: str | None = None) -> bool:
    """Return True if name or base_url references excluded Upwork marketplace."""
    if name and _UPWORK_NAME_RE.search(name):
        return True
    if base_url:
        lowered = base_url.strip().lower()
        if "upwork.com" in lowered:
            return True
        try:
            host = (urlsplit(lowered).hostname or "").strip().rstrip(".")
        except ValueError:
            host = ""
        if host == "upwork.com" or host.endswith(".upwork.com") or "upwork" in host:
            return True
    return False


def serialize_source(
    source: Source,
    *,
    qualification_rate_pct: float = 0.0,
    noise_rate_pct: float = 0.0,
    failure_rate_pct: float = 0.0,
) -> dict[str, Any]:
    """Serialize a Source ORM instance with secret-redacted config_json."""
    safe_config = redact_secrets(dict(source.config_json or {}))
    return SourceData(
        id=source.id,
        name=source.name,
        source_type=source.source_type,
        base_url=source.base_url,
        access_method=source.access_method,
        policy_status=source.policy_status,
        policy_evidence_url=source.policy_evidence_url,
        policy_reviewed_by=source.policy_reviewed_by,
        policy_reviewed_at=source.policy_reviewed_at,
        enabled=bool(source.enabled),
        scan_interval_seconds=int(source.scan_interval_seconds),
        rate_limit_rpm=source.rate_limit_rpm,
        last_attempt_at=source.last_attempt_at,
        last_success_at=source.last_success_at,
        next_scan_at=source.next_scan_at,
        health_status=source.health_status,
        consecutive_failures=int(getattr(source, "consecutive_failures", 0) or 0),
        qualification_rate_pct=float(qualification_rate_pct),
        noise_rate_pct=float(noise_rate_pct),
        failure_rate_pct=float(failure_rate_pct),
        config_json=safe_config if isinstance(safe_config, dict) else {},
        created_at=source.created_at,
        updated_at=source.updated_at,
    ).model_dump(mode="json")


def assert_source_scannable(source: Source, *, discovery_paused: bool = False) -> None:
    """Enforce fail-closed compliance and pause gates before scanning a source."""
    if is_upwork_source(name=source.name, base_url=source.base_url):
        raise PolicyViolationError(
            "Upwork is permanently blocked by compliance policy and cannot be scanned.",
            details={"source_id": str(source.id), "policy_status": PolicyStatus.BLOCKED.value},
        )
    if discovery_paused:
        raise PolicyViolationError(
            "Discovery is globally paused.",
            details={"source_id": str(source.id), "discovery_paused": True},
        )
    if source.policy_status != PolicyStatus.APPROVED:
        raise PolicyViolationError(
            f"Source policy_status is {source.policy_status.value}; only APPROVED sources may be scanned.",
            details={
                "source_id": str(source.id),
                "policy_status": source.policy_status.value,
            },
        )
    if not source.enabled:
        raise PolicyViolationError(
            "Source is disabled and cannot be scanned.",
            details={"source_id": str(source.id), "enabled": False},
        )


async def approve_source(
    session: AsyncSession,
    source: Source,
    *,
    policy_evidence_url: str,
    actor_id: str,
    reason: str = "Source passed individual compliance policy review",
    enable: bool = True,
    correlation_id: str | None = None,
) -> Source:
    """Transition a source to APPROVED with mandatory evidence URL, actor, and audit trail."""
    if not actor_id or not actor_id.strip():
        raise ValidationFailedError("Approving actor_id is required.")

    if is_upwork_source(name=source.name, base_url=source.base_url):
        source.policy_status = PolicyStatus.BLOCKED
        source.enabled = False
        source.health_status = SourceHealthStatus.PAUSED
        source.next_scan_at = None
        await session.flush()
        raise PolicyViolationError(
            "Upwork is permanently blocked and cannot be approved.",
            details={"source_id": str(source.id), "policy_status": PolicyStatus.BLOCKED.value},
        )

    if source.policy_status == PolicyStatus.BLOCKED:
        raise PolicyViolationError(
            "Source is BLOCKED by policy and cannot be approved.",
            details={"source_id": str(source.id), "policy_status": PolicyStatus.BLOCKED.value},
        )

    if not policy_evidence_url or not policy_evidence_url.strip():
        raise ValidationFailedError("policy_evidence_url is required to approve a source.")
    validated_evidence_url = validate_outbound_url_strict(policy_evidence_url.strip())

    before_snapshot = serialize_source(source)
    now = utc_now()

    source.policy_status = PolicyStatus.APPROVED
    source.policy_evidence_url = validated_evidence_url
    source.policy_reviewed_by = actor_id.strip()
    source.policy_reviewed_at = now
    source.enabled = bool(enable)
    source.health_status = SourceHealthStatus.HEALTHY if enable else SourceHealthStatus.PAUSED
    if enable:
        source.consecutive_failures = 0
        if source.next_scan_at is None:
            source.next_scan_at = now
    else:
        source.next_scan_at = None

    await session.flush()
    await session.refresh(source)

    await record_audit_event(
        session,
        actor_type="OPERATOR",
        actor_id=actor_id.strip(),
        action="APPROVE_SOURCE",
        entity_type="source",
        entity_id=str(source.id),
        before_json=before_snapshot,
        after_json=serialize_source(source),
        reason=reason.strip(),
        correlation_id=correlation_id,
    )
    return source


async def pause_source(
    session: AsyncSession,
    source: Source,
    *,
    actor_id: str,
    reason: str | None = None,
    correlation_id: str | None = None,
) -> Source:
    """Disable scheduled discovery for a source and mark health_status as PAUSED."""
    before_snapshot = serialize_source(source)
    source.enabled = False
    source.health_status = SourceHealthStatus.PAUSED
    source.next_scan_at = None
    await session.flush()
    await session.refresh(source)

    await record_audit_event(
        session,
        actor_type="OPERATOR",
        actor_id=actor_id.strip() or "operator",
        action="PAUSE_SOURCE",
        entity_type="source",
        entity_id=str(source.id),
        before_json=before_snapshot,
        after_json=serialize_source(source),
        reason=(reason or "Source paused by operator").strip(),
        correlation_id=correlation_id,
    )
    return source


async def block_source(
    session: AsyncSession,
    source: Source,
    *,
    actor_id: str,
    reason: str,
    correlation_id: str | None = None,
) -> Source:
    """Permanently block a source and force enabled=False."""
    if not reason or len(reason.strip()) < 3:
        raise ValidationFailedError("Blocking a source requires a reason of at least 3 characters.")

    before_snapshot = serialize_source(source)
    now = utc_now()
    source.policy_status = PolicyStatus.BLOCKED
    source.enabled = False
    source.health_status = SourceHealthStatus.PAUSED
    source.next_scan_at = None
    source.policy_reviewed_by = actor_id.strip() or "operator"
    source.policy_reviewed_at = now
    await session.flush()
    await session.refresh(source)

    await record_audit_event(
        session,
        actor_type="OPERATOR",
        actor_id=actor_id.strip() or "operator",
        action="BLOCK_SOURCE",
        entity_type="source",
        entity_id=str(source.id),
        before_json=before_snapshot,
        after_json=serialize_source(source),
        reason=reason.strip(),
        correlation_id=correlation_id,
    )
    return source


async def mark_review_due(
    session: AsyncSession,
    source: Source,
    *,
    actor_id: str,
    reason: str = "Source policy re-review required",
    correlation_id: str | None = None,
) -> Source:
    """Mark a source as REVIEW_DUE and fail closed (enabled=False) until re-approved."""
    if is_upwork_source(name=source.name, base_url=source.base_url):
        raise PolicyViolationError(
            "Upwork remains permanently BLOCKED and cannot transition to REVIEW_DUE.",
            details={"source_id": str(source.id)},
        )

    before_snapshot = serialize_source(source)
    source.policy_status = PolicyStatus.REVIEW_DUE
    source.enabled = False
    source.health_status = SourceHealthStatus.PAUSED
    source.next_scan_at = None
    await session.flush()
    await session.refresh(source)

    await record_audit_event(
        session,
        actor_type="OPERATOR",
        actor_id=actor_id.strip() or "operator",
        action="REVIEW_DUE_SOURCE",
        entity_type="source",
        entity_id=str(source.id),
        before_json=before_snapshot,
        after_json=serialize_source(source),
        reason=reason.strip(),
        correlation_id=correlation_id,
    )
    return source
