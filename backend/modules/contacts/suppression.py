"""Central opt-out and do-not-contact suppression service."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import ConflictError, NotFoundError, ValidationFailedError
from backend.db.base import utc_now
from backend.db.models.enums import ContactStatus
from backend.db.models.job import Job
from backend.db.models.outreach import Contact, SuppressionEntry
from backend.modules.audit.service import record_audit_event


def normalize_email(email: str) -> str:
    """Normalize an email address to lowercase stripped canonical form."""
    return (email or "").strip().lower()


def extract_email_domain(email: str) -> str:
    """Extract lowercase domain from a normalized email address."""
    normalized = normalize_email(email)
    if "@" not in normalized:
        return ""
    return normalized.rsplit("@", 1)[1].strip().lower()


def normalize_domain(domain: str) -> str:
    """Normalize a domain string by stripping whitespace, leading @, and lowercasing."""
    cleaned = (domain or "").strip().lower().lstrip("@").rstrip(".")
    return cleaned


class SuppressionService:
    """Manages active email and domain suppression entries checked before every send."""

    @staticmethod
    async def is_suppressed(
        session: AsyncSession,
        *,
        email: str | None = None,
        domain: str | None = None,
    ) -> tuple[bool, SuppressionEntry | None]:
        """Return (True, matching_entry) if an active email or domain suppression matches."""
        norm_email = normalize_email(email) if email else ""
        norm_domain = normalize_domain(domain) if domain else ""
        if not norm_domain and norm_email:
            norm_domain = extract_email_domain(norm_email)

        conditions = []
        if norm_email:
            conditions.append(SuppressionEntry.email_normalized == norm_email)
        if norm_domain:
            conditions.append(SuppressionEntry.domain == norm_domain)

        if not conditions:
            return False, None

        stmt = (
            select(SuppressionEntry)
            .where(SuppressionEntry.active.is_(True), or_(*conditions))
            .order_by(SuppressionEntry.created_at.desc())
            .limit(1)
        )
        match = (await session.execute(stmt)).scalar_one_or_none()
        return (match is not None), match

    @staticmethod
    def _validate_inputs(
        *,
        email: str | None,
        domain: str | None,
        reason: str,
        source: str,
    ) -> tuple[str | None, str | None, str, str]:
        norm_email = normalize_email(email) if email and email.strip() else None
        norm_domain = normalize_domain(domain) if domain and domain.strip() else None
        if norm_email and "@" not in norm_email:
            raise ValidationFailedError(
                "Invalid email format for suppression entry.",
                details={"field": "email"},
            )
        if norm_email and not norm_domain:
            norm_domain = extract_email_domain(norm_email) or None
        if not norm_email and not norm_domain:
            raise ValidationFailedError(
                "At least one of email or domain is required for a suppression entry."
            )
        cleaned_reason = (reason or "").strip()
        if len(cleaned_reason) < 3:
            raise ValidationFailedError(
                "Suppression reason must be at least 3 characters.",
                details={"field": "reason"},
            )
        cleaned_source = (source or "manual").strip() or "manual"
        return norm_email, norm_domain, cleaned_reason, cleaned_source

    @staticmethod
    async def create_suppression(
        session: AsyncSession,
        *,
        email: str | None = None,
        domain: str | None = None,
        reason: str,
        source: str = "manual",
        actor_type: str = "OPERATOR",
        actor_id: str = "operator",
        correlation_id: str | None = None,
        commit: bool = False,
    ) -> SuppressionEntry:
        """Create a new active SuppressionEntry and record an AuditEvent."""
        norm_email, norm_domain, cleaned_reason, cleaned_source = (
            SuppressionService._validate_inputs(
                email=email, domain=domain, reason=reason, source=source
            )
        )

        if norm_email is not None:
            existing = (
                await session.execute(
                    select(SuppressionEntry).where(
                        SuppressionEntry.active.is_(True),
                        SuppressionEntry.email_normalized == norm_email,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                raise ConflictError(
                    f"Active suppression entry already exists for {norm_email}.",
                    details={"email_normalized": norm_email, "suppression_id": str(existing.id)},
                )
        elif norm_domain is not None:
            existing_dom = (
                await session.execute(
                    select(SuppressionEntry).where(
                        SuppressionEntry.active.is_(True),
                        SuppressionEntry.email_normalized.is_(None),
                        SuppressionEntry.domain == norm_domain,
                    )
                )
            ).scalar_one_or_none()
            if existing_dom is not None:
                raise ConflictError(
                    f"Active domain suppression entry already exists for {norm_domain}.",
                    details={"domain": norm_domain, "suppression_id": str(existing_dom.id)},
                )

        entry = SuppressionEntry(
            email_normalized=norm_email,
            domain=norm_domain,
            reason=cleaned_reason,
            source=cleaned_source,
            active=True,
        )
        session.add(entry)
        await session.flush()

        # Immediately mark matching active contacts as REJECTED and resync Job.contact_status
        matching_contacts: list[Contact] = []
        if norm_email is not None:
            matching_contacts = list(
                (
                    await session.execute(
                        select(Contact).where(
                            Contact.contact_status != ContactStatus.REJECTED,
                            or_(
                                Contact.email_normalized == norm_email,
                                func.lower(func.coalesce(Contact.email_address, "")) == norm_email,
                            ),
                        )
                    )
                )
                .scalars()
                .all()
            )
        elif norm_domain is not None:
            candidates = list(
                (
                    await session.execute(
                        select(Contact).where(
                            Contact.contact_status != ContactStatus.REJECTED,
                            Contact.email_address.is_not(None),
                        )
                    )
                )
                .scalars()
                .all()
            )
            matching_contacts = [
                c
                for c in candidates
                if extract_email_domain(c.email_normalized or c.email_address or "") == norm_domain
            ]

        affected_job_ids: set[uuid.UUID] = set()
        now = utc_now()
        for contact in matching_contacts:
            contact.contact_status = ContactStatus.REJECTED
            contact.verification_method = "suppressed"
            contact.verified_at = now
            affected_job_ids.add(contact.job_id)

        if affected_job_ids:
            await session.flush()
            for job_id in affected_job_ids:
                job_row = await session.get(Job, job_id)
                if job_row is None:
                    continue
                job_contacts = list(
                    (
                        await session.execute(
                            select(Contact).where(Contact.job_id == job_id)
                        )
                    )
                    .scalars()
                    .all()
                )
                statuses = {c.contact_status for c in job_contacts}
                if ContactStatus.GMAIL_READY in statuses:
                    job_row.contact_status = ContactStatus.GMAIL_READY
                elif ContactStatus.PLATFORM_ONLY in statuses:
                    job_row.contact_status = ContactStatus.PLATFORM_ONLY
                elif ContactStatus.REJECTED in statuses:
                    job_row.contact_status = ContactStatus.REJECTED
                else:
                    job_row.contact_status = ContactStatus.PLATFORM_ONLY
            await session.flush()

        await record_audit_event(
            session,
            actor_type=actor_type,
            actor_id=actor_id,
            action="CREATE_SUPPRESSION",
            entity_type="suppression_entry",
            entity_id=str(entry.id),
            after_json={
                "email_normalized": entry.email_normalized,
                "domain": entry.domain,
                "reason": entry.reason,
                "source": entry.source,
                "active": entry.active,
            },
            reason=cleaned_reason,
            correlation_id=correlation_id,
        )

        if commit:
            await session.commit()
            await session.refresh(entry)
        return entry

    @staticmethod
    async def ensure_suppressed(
        session: AsyncSession,
        *,
        email: str | None = None,
        domain: str | None = None,
        reason: str,
        source: str = "reply_sync",
        actor_type: str = "SYSTEM",
        actor_id: str = "reply_sync",
        correlation_id: str | None = None,
        commit: bool = False,
    ) -> SuppressionEntry:
        """Idempotently ensure an active suppression entry exists (used by opt-out sync)."""
        norm_email, norm_domain, cleaned_reason, cleaned_source = (
            SuppressionService._validate_inputs(
                email=email, domain=domain, reason=reason, source=source
            )
        )

        if norm_email is not None:
            existing = (
                await session.execute(
                    select(SuppressionEntry).where(
                        SuppressionEntry.active.is_(True),
                        SuppressionEntry.email_normalized == norm_email,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                return existing

        return await SuppressionService.create_suppression(
            session,
            email=norm_email,
            domain=norm_domain if norm_email is None else None,
            reason=cleaned_reason,
            source=cleaned_source,
            actor_type=actor_type,
            actor_id=actor_id,
            correlation_id=correlation_id,
            commit=commit,
        )

    @staticmethod
    async def deactivate_suppression(
        session: AsyncSession,
        suppression_id: uuid.UUID,
        *,
        actor_id: str,
        reason: str | None = None,
        correlation_id: str | None = None,
        commit: bool = False,
    ) -> SuppressionEntry:
        """Deactivate a suppression entry with an immutable audit event."""
        entry = await session.get(SuppressionEntry, suppression_id)
        if entry is None:
            raise NotFoundError(f"Suppression entry {suppression_id} not found.")
        if not entry.active:
            raise ConflictError("Suppression entry is already inactive.")

        before_snapshot: dict[str, Any] = {
            "email_normalized": entry.email_normalized,
            "domain": entry.domain,
            "active": entry.active,
        }
        entry.active = False
        await session.flush()

        resolved_reason = (reason or "").strip() or "Operator deactivated suppression entry."
        await record_audit_event(
            session,
            actor_type="OPERATOR",
            actor_id=actor_id.strip() or "operator",
            action="DEACTIVATE_SUPPRESSION",
            entity_type="suppression_entry",
            entity_id=str(entry.id),
            before_json=before_snapshot,
            after_json={
                "email_normalized": entry.email_normalized,
                "domain": entry.domain,
                "active": False,
            },
            reason=resolved_reason,
            correlation_id=correlation_id,
        )

        if commit:
            await session.commit()
            await session.refresh(entry)
        return entry

    @staticmethod
    async def list_suppressions(
        session: AsyncSession,
        *,
        active: bool | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> tuple[list[SuppressionEntry], int]:
        stmt = select(SuppressionEntry)
        count_stmt = select(func.count()).select_from(SuppressionEntry)

        if active is not None:
            stmt = stmt.where(SuppressionEntry.active == active)
            count_stmt = count_stmt.where(SuppressionEntry.active == active)

        if q and q.strip():
            term = f"%{q.strip().lower()}%"
            cond = or_(
                func.lower(func.coalesce(SuppressionEntry.email_normalized, "")).like(term),
                func.lower(func.coalesce(SuppressionEntry.domain, "")).like(term),
                func.lower(SuppressionEntry.reason).like(term),
            )
            stmt = stmt.where(cond)
            count_stmt = count_stmt.where(cond)

        total = int((await session.execute(count_stmt)).scalar_one() or 0)
        offset = max(0, (page - 1) * page_size)
        rows = list(
            (
                await session.execute(
                    stmt.order_by(SuppressionEntry.created_at.desc())
                    .offset(offset)
                    .limit(page_size)
                )
            )
            .scalars()
            .all()
        )
        return rows, total
