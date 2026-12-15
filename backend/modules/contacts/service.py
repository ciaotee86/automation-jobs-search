"""Contact discovery, validation, and status assignment service."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import NotFoundError
from backend.db.base import utc_now
from backend.db.models.enums import ContactStatus, JobLifecycleStatus, PolicyStatus
from backend.db.models.job import Job, JobEvidence
from backend.db.models.outreach import Contact
from backend.db.models.source import RawRecord, Source
from backend.modules.audit.service import record_audit_event
from backend.modules.contacts.extractor import (
    classify_contact_type,
    extract_evidence_backed_emails,
    verify_email_is_evidence_backed,
)
from backend.modules.contacts.suppression import SuppressionService, normalize_email
from backend.modules.contacts.validator import MxResolver, validate_email_syntax_and_mx
from backend.modules.sources.policy import is_platform_messaging_only_source


class ContactService:
    """Discovers, validates, and persists Contact records without guessing emails."""

    @staticmethod
    async def _load_job_raw_records(
        session: AsyncSession,
        job: Job,
        evidences: Sequence[JobEvidence],
    ) -> list[RawRecord]:
        raw_ids = {ev.raw_record_id for ev in evidences if ev.raw_record_id is not None}
        if raw_ids:
            rows = list(
                (
                    await session.execute(
                        select(RawRecord).where(RawRecord.id.in_(list(raw_ids)))
                    )
                )
                .scalars()
                .all()
            )
            if rows:
                return rows

        # Fallback: match by canonical URL / external_id on same primary_source_id.
        stmt = select(RawRecord).where(RawRecord.source_id == job.primary_source_id)
        if job.external_id:
            stmt = stmt.where(RawRecord.external_id == job.external_id)
        else:
            stmt = stmt.where(RawRecord.source_url == job.canonical_url)
        return list((await session.execute(stmt)).scalars().all())

    @staticmethod
    def _compute_best_job_contact_status(contacts: Sequence[Contact]) -> ContactStatus:
        statuses = {c.contact_status for c in contacts}
        if ContactStatus.GMAIL_READY in statuses:
            return ContactStatus.GMAIL_READY
        if ContactStatus.PLATFORM_ONLY in statuses:
            return ContactStatus.PLATFORM_ONLY
        if ContactStatus.REJECTED in statuses:
            return ContactStatus.REJECTED
        return ContactStatus.PLATFORM_ONLY

    @staticmethod
    async def discover_and_persist_contacts(
        session: AsyncSession,
        job: Job,
        *,
        source: Source | None = None,
        evidences: Sequence[JobEvidence] | None = None,
        raw_records: Sequence[RawRecord] | None = None,
        candidate_emails: Sequence[str] | None = None,
        mx_resolver: MxResolver | None = None,
        actor_id: str = "contact_discovery",
        correlation_id: str | None = None,
        commit: bool = False,
    ) -> list[Contact]:
        """Discover and validate contacts for a Job; reject any unbacked/guessed email."""
        resolved_source = source or await session.get(Source, job.primary_source_id)
        resolved_evidences = (
            list(evidences)
            if evidences is not None
            else list(
                (
                    await session.execute(
                        select(JobEvidence).where(JobEvidence.job_id == job.id)
                    )
                )
                .scalars()
                .all()
            )
        )
        resolved_raw_records = (
            list(raw_records)
            if raw_records is not None
            else await ContactService._load_job_raw_records(
                session, job, resolved_evidences
            )
        )

        existing_contacts = list(
            (
                await session.execute(
                    select(Contact).where(Contact.job_id == job.id)
                )
            )
            .scalars()
            .all()
        )
        by_norm_email = {
            normalize_email(c.email_normalized or c.email_address or ""): c
            for c in existing_contacts
            if (c.email_normalized or c.email_address)
        }

        candidates_checked: list[tuple[str, str | None, str | None, bool, str | None]] = []

        if candidate_emails is not None:
            for raw_candidate in candidate_emails:
                ev_check = verify_email_is_evidence_backed(
                    raw_candidate,
                    source=resolved_source,
                    evidences=resolved_evidences,
                    raw_records=resolved_raw_records,
                )
                candidates_checked.append(
                    (
                        ev_check.email_address,
                        ev_check.evidence_url,
                        ev_check.evidence_text,
                        ev_check.backed,
                        ev_check.rejection_reason,
                    )
                )

        extracted = extract_evidence_backed_emails(
            source=resolved_source,
            evidences=resolved_evidences,
            raw_records=resolved_raw_records,
        )
        seen_norms = {normalize_email(item[0]) for item in candidates_checked}
        for item in extracted:
            if item.email_normalized not in seen_norms:
                seen_norms.add(item.email_normalized)
                candidates_checked.append(
                    (
                        item.email_address,
                        item.evidence_url,
                        item.evidence_text,
                        True,
                        None,
                    )
                )

        now = utc_now()
        platform_messaging_only = bool(
            resolved_source is not None
            and is_platform_messaging_only_source(
                name=resolved_source.name,
                base_url=resolved_source.base_url,
                config_json=resolved_source.config_json,
            )
        )
        persisted_contacts: list[Contact] = []

        for raw_email, ev_url, ev_text, is_backed, backing_err in candidates_checked:
            norm_email = normalize_email(raw_email)
            if not norm_email:
                continue

            if not is_backed:
                status = ContactStatus.REJECTED
                method = "anti_guessing_rejected"
                safe_ev_url = None
                safe_ev_text = backing_err
            else:
                val_res = validate_email_syntax_and_mx(raw_email, mx_resolver=mx_resolver)
                if not val_res.valid:
                    status = ContactStatus.REJECTED
                    method = val_res.verification_method
                    safe_ev_url = ev_url
                    safe_ev_text = ev_text
                else:
                    suppressed, _ = await SuppressionService.is_suppressed(
                        session, email=val_res.email_normalized
                    )
                    if suppressed:
                        status = ContactStatus.REJECTED
                        method = "suppressed"
                        safe_ev_url = ev_url
                        safe_ev_text = ev_text
                    elif platform_messaging_only:
                        status = ContactStatus.PLATFORM_ONLY
                        method = "platform_messaging_only_policy"
                        safe_ev_url = ev_url or job.canonical_url
                        safe_ev_text = (
                            ev_text
                            or f"Source enforces platform_messaging_only policy; email {raw_email} not permitted for Gmail outreach."
                        )
                    else:
                        status = ContactStatus.GMAIL_READY
                        method = val_res.verification_method
                        safe_ev_url = ev_url or job.canonical_url
                        safe_ev_text = ev_text or f"Verified email {raw_email}"

                        has_contact_evidence = any(
                            ev.evidence_type == "contact"
                            and norm_email in (ev.quoted_text or "").lower()
                            for ev in resolved_evidences
                        )
                        if not has_contact_evidence:
                            new_ev = JobEvidence(
                                job_id=job.id,
                                raw_record_id=(
                                    resolved_raw_records[0].id
                                    if resolved_raw_records
                                    else None
                                ),
                                evidence_type="contact",
                                field_name="email_address",
                                quoted_text=safe_ev_text,
                                source_url=safe_ev_url,
                                observed_at=now,
                            )
                            session.add(new_ev)
                            resolved_evidences.append(new_ev)

            contact = by_norm_email.get(norm_email)
            if contact is None:
                contact = Contact(
                    job_id=job.id,
                    email_address=raw_email,
                    email_normalized=norm_email,
                    contact_type=classify_contact_type(norm_email),
                    contact_status=status,
                    evidence_url=safe_ev_url,
                    evidence_text=safe_ev_text,
                    verified_at=now,
                    verification_method=method,
                )
                session.add(contact)
                by_norm_email[norm_email] = contact
                existing_contacts.append(contact)
            else:
                contact.email_address = raw_email
                contact.email_normalized = norm_email
                contact.contact_type = classify_contact_type(norm_email)
                contact.contact_status = status
                contact.evidence_url = safe_ev_url
                contact.evidence_text = safe_ev_text
                contact.verified_at = now
                contact.verification_method = method

            persisted_contacts.append(contact)

        if not persisted_contacts and not existing_contacts:
            platform_contact = Contact(
                job_id=job.id,
                email_address=None,
                email_normalized=None,
                contact_type="platform",
                contact_status=ContactStatus.PLATFORM_ONLY,
                evidence_url=job.canonical_url,
                evidence_text="No permitted evidence-backed email found; preserve as PLATFORM_ONLY.",
                verified_at=now,
                verification_method="platform_only_fallback",
            )
            session.add(platform_contact)
            existing_contacts.append(platform_contact)
            persisted_contacts.append(platform_contact)

        await session.flush()

        best_status = ContactService._compute_best_job_contact_status(existing_contacts)
        job.contact_status = best_status
        if job.lifecycle_status in {
            JobLifecycleStatus.QUALIFIED,
            JobLifecycleStatus.DEEP_ANALYZED,
            JobLifecycleStatus.CONTACT_PENDING,
        }:
            job.lifecycle_status = JobLifecycleStatus.CONTACT_READY

        await session.flush()
        await record_audit_event(
            session,
            actor_type="SYSTEM",
            actor_id=actor_id,
            action="CONTACT_DISCOVERY_COMPLETED",
            entity_type="job",
            entity_id=str(job.id),
            after_json={
                "job_contact_status": best_status.value,
                "contact_count": len(existing_contacts),
                "source_policy_status": (
                    resolved_source.policy_status.value
                    if resolved_source is not None
                    else PolicyStatus.PENDING_REVIEW.value
                ),
            },
            reason="Executed evidence-backed contact discovery and validation.",
            correlation_id=correlation_id,
        )

        if commit:
            await session.commit()
            for c in existing_contacts:
                await session.refresh(c)

        return existing_contacts

    @staticmethod
    async def validate_existing_contact(
        session: AsyncSession,
        job_id: uuid.UUID,
        contact_id: uuid.UUID,
        *,
        mx_resolver: MxResolver | None = None,
        actor_id: str = "operator",
        correlation_id: str | None = None,
        commit: bool = False,
    ) -> Contact:
        """Re-validate an existing Contact against evidence, syntax, MX, and suppression."""
        job = await session.get(Job, job_id)
        if job is None:
            raise NotFoundError(f"Job {job_id} not found.")
        contact = await session.get(Contact, contact_id)
        if contact is None or contact.job_id != job.id:
            raise NotFoundError(f"Contact {contact_id} not found for job {job_id}.")

        if not contact.email_address:
            contact.contact_status = ContactStatus.PLATFORM_ONLY
            contact.verified_at = utc_now()
            contact.verification_method = "platform_only_no_email"
        else:
            source = await session.get(Source, job.primary_source_id)
            evidences = list(
                (
                    await session.execute(
                        select(JobEvidence).where(JobEvidence.job_id == job.id)
                    )
                )
                .scalars()
                .all()
            )
            raw_records = await ContactService._load_job_raw_records(
                session, job, evidences
            )
            ev_check = verify_email_is_evidence_backed(
                contact.email_address,
                source=source,
                evidences=evidences,
                raw_records=raw_records,
            )
            now = utc_now()
            if not ev_check.backed:
                contact.contact_status = ContactStatus.REJECTED
                contact.verification_method = "anti_guessing_rejected"
                contact.verified_at = now
            else:
                val_res = validate_email_syntax_and_mx(
                    contact.email_address, mx_resolver=mx_resolver
                )
                if not val_res.valid:
                    contact.contact_status = ContactStatus.REJECTED
                    contact.verification_method = val_res.verification_method
                    contact.verified_at = now
                else:
                    suppressed, _ = await SuppressionService.is_suppressed(
                        session, email=val_res.email_normalized
                    )
                    if suppressed:
                        contact.contact_status = ContactStatus.REJECTED
                        contact.verification_method = "suppressed"
                        contact.verified_at = now
                    elif (
                        source is not None
                        and is_platform_messaging_only_source(
                            name=source.name,
                            base_url=source.base_url,
                            config_json=source.config_json,
                        )
                    ):
                        contact.contact_status = ContactStatus.PLATFORM_ONLY
                        contact.email_normalized = val_res.email_normalized
                        contact.evidence_url = ev_check.evidence_url or job.canonical_url
                        contact.evidence_text = ev_check.evidence_text or contact.evidence_text
                        contact.verification_method = "platform_messaging_only_policy"
                        contact.verified_at = now
                    else:
                        contact.contact_status = ContactStatus.GMAIL_READY
                        contact.email_normalized = val_res.email_normalized
                        contact.evidence_url = ev_check.evidence_url or job.canonical_url
                        contact.evidence_text = ev_check.evidence_text or contact.evidence_text
                        contact.verification_method = val_res.verification_method
                        contact.verified_at = now

        all_contacts = list(
            (
                await session.execute(select(Contact).where(Contact.job_id == job.id))
            )
            .scalars()
            .all()
        )
        job.contact_status = ContactService._compute_best_job_contact_status(all_contacts)
        await session.flush()

        await record_audit_event(
            session,
            actor_type="OPERATOR",
            actor_id=actor_id,
            action="VALIDATE_CONTACT",
            entity_type="contact",
            entity_id=str(contact.id),
            after_json={
                "job_id": str(job.id),
                "contact_status": contact.contact_status.value,
                "verification_method": contact.verification_method,
            },
            reason="Manual contact validation executed.",
            correlation_id=correlation_id,
        )

        if commit:
            await session.commit()
            await session.refresh(contact)
        return contact
