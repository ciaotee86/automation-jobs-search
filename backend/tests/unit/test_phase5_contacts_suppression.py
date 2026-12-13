"""Phase 5 unit tests (T025) for evidence-backed contact extraction, anti-guessing, PLATFORM_ONLY, and SuppressionService."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings
from backend.core.errors import ConflictError, PolicyViolationError, SendBlockedError
from backend.db.models import (
    AuditEvent,
    Capability,
    Job,
    JobEvidence,
    OutreachMessage,
    RawRecord,
    Source,
    SuppressionEntry,
)
from backend.db.models.enums import (
    AccessMethod,
    CapabilityLevel,
    ContactStatus,
    DraftStatus,
    EngagementType,
    JobLifecycleStatus,
    OutreachMode,
    PolicyStatus,
    RemoteStatus,
    SourceHealthStatus,
    SourceType,
)
from backend.integrations.gemini.client import MockGeminiClient
from backend.integrations.gmail.client import MockGmailClient
from backend.modules.contacts.extractor import (
    extract_evidence_backed_emails,
    verify_email_is_evidence_backed,
)
from backend.modules.contacts.service import ContactService
from backend.modules.contacts.suppression import SuppressionService
from backend.modules.contacts.validator import validate_email_syntax_and_mx
from backend.modules.outreach.drafter import OutreachDrafter
from backend.modules.outreach.service import OutreachService


async def _seed_source_and_job(
    session: AsyncSession,
    *,
    policy_status: PolicyStatus = PolicyStatus.APPROVED,
    lifecycle_status: JobLifecycleStatus = JobLifecycleStatus.DEEP_ANALYZED,
) -> tuple[Source, Job]:
    source = Source(
        name=f"Contacts Source {uuid.uuid4().hex[:6]}",
        source_type=SourceType.JOB_BOARD,
        base_url=f"https://contacts-{uuid.uuid4().hex[:6]}.example.org/jobs",
        access_method=AccessMethod.MANUAL_IMPORT,
        policy_status=policy_status,
        policy_evidence_url="https://example.org/terms",
        policy_reviewed_by="operator",
        enabled=(policy_status == PolicyStatus.APPROVED),
        scan_interval_seconds=3600,
        health_status=SourceHealthStatus.HEALTHY,
    )
    session.add(source)
    await session.flush()

    job = Job(
        primary_source_id=source.id,
        external_id=f"ext-{uuid.uuid4().hex[:8]}",
        canonical_url=f"https://contacts.example.org/jobs/{uuid.uuid4()}",
        title="Remote Python Webhook Contractor",
        description="Build an async FastAPI webhook connector and automated test suite.",
        country_code="US",
        remote_status=RemoteStatus.REMOTE,
        engagement_type=EngagementType.CONTRACT,
        lifecycle_status=lifecycle_status,
        dedupe_fingerprint=f"fp-{uuid.uuid4()}",
    )
    session.add(job)
    await session.flush()
    return source, job


class TestEvidenceBackedContactExtraction:
    """Verify email extraction only succeeds from APPROVED source RawRecord/JobEvidence."""

    async def test_extracts_and_validates_emails_from_raw_record_and_evidence_of_approved_source(
        self,
        db_session: AsyncSession,
    ) -> None:
        source, job = await _seed_source_and_job(db_session, policy_status=PolicyStatus.APPROVED)

        raw_record = RawRecord(
            source_id=source.id,
            external_id=job.external_id,
            source_url=job.canonical_url,
            content_hash=f"hash-{uuid.uuid4()}",
            payload_text="Please email Hiring.Lead@AcmeCorp.IO to share questions.",
            payload_json={"contact_note": "cc ops@gmail.com"},
        )
        evidence = JobEvidence(
            job_id=job.id,
            raw_record=raw_record,
            evidence_type="raw_capture",
            field_name="description",
            quoted_text="Direct engineering contact: founder@startup-client.dev",
            source_url=job.canonical_url,
        )
        db_session.add_all([raw_record, evidence])
        await db_session.flush()

        extracted = extract_evidence_backed_emails(
            source=source,
            evidences=[evidence],
            raw_records=[raw_record],
        )
        by_norm = {item.email_normalized: item for item in extracted}
        assert set(by_norm) == {
            "founder@startup-client.dev",
            "hiring.lead@acmecorp.io",
            "ops@gmail.com",
        }
        assert by_norm["founder@startup-client.dev"].contact_type == "business"
        assert by_norm["founder@startup-client.dev"].backed is True
        assert by_norm["hiring.lead@acmecorp.io"].contact_type == "business"
        assert by_norm["ops@gmail.com"].contact_type == "personal"

        contacts = await ContactService.discover_and_persist_contacts(
            db_session,
            job,
            source=source,
            evidences=[evidence],
            raw_records=[raw_record],
            mx_resolver=lambda domain: [f"mx1.{domain}"],
            commit=True,
        )
        assert len(contacts) == 3
        assert all(c.contact_status == ContactStatus.GMAIL_READY for c in contacts)
        assert all(c.verification_method == "evidence_plus_mx" for c in contacts)
        await db_session.refresh(job)
        assert job.contact_status == ContactStatus.GMAIL_READY
        assert job.lifecycle_status == JobLifecycleStatus.CONTACT_READY

    async def test_unapproved_source_blocks_email_extraction(
        self,
        db_session: AsyncSession,
    ) -> None:
        source, job = await _seed_source_and_job(db_session, policy_status=PolicyStatus.PENDING_REVIEW)
        raw_record = RawRecord(
            source_id=source.id,
            external_id=job.external_id,
            source_url=job.canonical_url,
            content_hash=f"hash-{uuid.uuid4()}",
            payload_text="Contact hiring@unapproved.example",
        )
        evidence = JobEvidence(
            job_id=job.id,
            evidence_type="raw_capture",
            field_name="description",
            quoted_text="Contact hiring@unapproved.example",
            source_url=job.canonical_url,
        )
        db_session.add_all([raw_record, evidence])
        await db_session.flush()

        assert (
            extract_evidence_backed_emails(
                source=source, evidences=[evidence], raw_records=[raw_record]
            )
            == []
        )
        check = verify_email_is_evidence_backed(
            "hiring@unapproved.example",
            source=source,
            evidences=[evidence],
            raw_records=[raw_record],
        )
        assert check.backed is False
        assert "PENDING_REVIEW" in (check.rejection_reason or "")


class TestAntiGuessingAndValidationGuards:
    """Verify guessed/fabricated emails are rejected and PLATFORM_ONLY fallback applies."""

    async def test_anti_guessing_guard_rejects_inferred_email_absent_from_evidence(
        self,
        db_session: AsyncSession,
    ) -> None:
        source, job = await _seed_source_and_job(db_session, policy_status=PolicyStatus.APPROVED)
        raw_record = RawRecord(
            source_id=source.id,
            external_id=job.external_id,
            source_url=job.canonical_url,
            content_hash=f"hash-{uuid.uuid4()}",
            payload_text="Acme Corp is hiring a remote FastAPI contractor. Apply via portal.",
        )
        evidence = JobEvidence(
            job_id=job.id,
            raw_record=raw_record,
            evidence_type="raw_capture",
            field_name="description",
            quoted_text="Acme Corp is hiring a remote FastAPI contractor. Apply via portal.",
            source_url=job.canonical_url,
        )
        db_session.add_all([raw_record, evidence])
        await db_session.flush()

        guessed_check = verify_email_is_evidence_backed(
            "ceo@acmecorp.com",
            source=source,
            evidences=[evidence],
            raw_records=[raw_record],
        )
        assert guessed_check.backed is False
        assert guessed_check.evidence_url is None
        assert "guessed/inferred" in (guessed_check.rejection_reason or "").lower()

        persisted = await ContactService.discover_and_persist_contacts(
            db_session,
            job,
            source=source,
            evidences=[evidence],
            raw_records=[raw_record],
            candidate_emails=["ceo@acmecorp.com", "info@acmecorp.com"],
            mx_resolver=lambda domain: [f"mx.{domain}"],
            commit=True,
        )
        assert len(persisted) == 2
        assert all(c.contact_status == ContactStatus.REJECTED for c in persisted)
        assert all(c.verification_method == "anti_guessing_rejected" for c in persisted)
        assert all(c.evidence_url is None for c in persisted)

        await db_session.refresh(job)
        assert job.contact_status == ContactStatus.REJECTED

    def test_syntax_and_mx_validation_rejects_invalid_domains_and_missing_mx(self) -> None:
        bad_syntax = validate_email_syntax_and_mx("bad..email@example.com")
        assert bad_syntax.valid is False
        assert bad_syntax.verification_method == "syntax_invalid"

        disallowed_tld = validate_email_syntax_and_mx("ops@server.local")
        assert disallowed_tld.valid is False
        assert disallowed_tld.verification_method == "syntax_invalid"

        missing_mx = validate_email_syntax_and_mx(
            "ops@no-mx-domain.example", mx_resolver=lambda _dom: []
        )
        assert missing_mx.valid is False
        assert missing_mx.verification_method == "mx_invalid"

        ok = validate_email_syntax_and_mx(
            "Ops@ValidDomain.com", mx_resolver=lambda _dom: ["ASPMX.L.GOOGLE.COM."]
        )
        assert ok.valid is True
        assert ok.email_normalized == "ops@validdomain.com"
        assert ok.mx_hosts == ["aspmx.l.google.com"]
        assert ok.verification_method == "evidence_plus_mx"


class TestPlatformOnlyNoGmailDraftOrSend:
    """Verify PLATFORM_ONLY jobs cannot generate Gmail outreach drafts or transmit email."""

    async def test_platform_only_job_creates_no_gmail_draft_and_blocks_send(
        self,
        db_session: AsyncSession,
        test_settings: Settings,
    ) -> None:
        source, job = await _seed_source_and_job(db_session, policy_status=PolicyStatus.APPROVED)
        raw_record = RawRecord(
            source_id=source.id,
            external_id=job.external_id,
            source_url=job.canonical_url,
            content_hash=f"hash-{uuid.uuid4()}",
            payload_text="Apply directly on the job board portal only; no direct email listed.",
        )
        evidence = JobEvidence(
            job_id=job.id,
            raw_record=raw_record,
            evidence_type="raw_capture",
            field_name="description",
            quoted_text="Apply directly on the job board portal only; no direct email listed.",
            source_url=job.canonical_url,
        )
        cap = Capability(
            service_group="Automation",
            capability_name="Webhook Integration",
            level=CapabilityLevel.L1_PROVEN,
            evidence_description="Built webhook integrations.",
            limitations="Short-term only.",
            active=True,
        )
        db_session.add_all([raw_record, evidence, cap])
        await db_session.flush()

        contacts = await ContactService.discover_and_persist_contacts(
            db_session,
            job,
            source=source,
            evidences=[evidence],
            raw_records=[raw_record],
            mx_resolver=lambda _: ["mx.example.org"],
            commit=True,
        )
        assert len(contacts) == 1
        platform_contact = contacts[0]
        assert platform_contact.contact_status == ContactStatus.PLATFORM_ONLY
        assert platform_contact.email_address is None
        assert job.contact_status == ContactStatus.PLATFORM_ONLY

        gemini_spy = MockGeminiClient(
            responses=[
                {
                    "schema_version": "outreach-draft-output.v1",
                    "language": "en",
                    "subject": "Should never be generated",
                    "body_text": "Should never call LLM for PLATFORM_ONLY.",
                    "evidence_ids": [str(evidence.id)],
                    "capability_ids": [str(cap.id)],
                }
            ]
        )
        drafter = OutreachDrafter(gemini_spy, settings=test_settings)

        with pytest.raises(PolicyViolationError) as exc_draft:
            await drafter.generate_draft(
                db_session,
                job=job,
                contact=platform_contact,
                evidences=[evidence],
                capabilities=[cap],
                language="en",
            )
        assert exc_draft.value.code == "CONTACT_NOT_GMAIL_READY"
        assert gemini_spy.requests == []

        drafts = (
            await db_session.execute(
                select(OutreachMessage).where(OutreachMessage.job_id == job.id)
            )
        ).scalars().all()
        assert drafts == []

        # Defense-in-depth: even if a draft row existed pointing at PLATFORM_ONLY, send_draft blocks
        forced_msg = OutreachMessage(
            job_id=job.id,
            contact_id=platform_contact.id,
            language="en",
            subject="Forced subject",
            body_text="Forced body text for testing policy gate defense-in-depth.",
            draft_status=DraftStatus.APPROVED,
            sending_mode_at_creation=OutreachMode.APPROVAL,
            approval_status="APPROVED",
            evidence_ids_json=[str(evidence.id)],
        )
        db_session.add(forced_msg)
        await db_session.flush()

        approval_cfg = test_settings.model_copy(
            update={
                "outreach_mode": "approval",
                "gmail_mcp_allow_send": True,
                "outreach_global_pause": False,
                "gmail_sender_email": "ops@example.org",
            }
        )
        gmail_spy = MockGmailClient(sender_email="ops@example.org")
        with pytest.raises(SendBlockedError) as exc_send:
            await OutreachService.send_draft(
                db_session,
                forced_msg.id,
                idempotency_key="platform-only-block-001",
                actor_id="operator",
                settings=approval_cfg,
                gmail_client=gmail_spy,
                commit=True,
            )
        assert exc_send.value.code == "SEND_BLOCKED"
        assert gmail_spy.sent_requests == []


class TestSuppressionService:
    """Verify email/domain suppression blocking, contact rejection, and audited deactivation."""

    async def test_suppression_blocks_normalized_email_and_domain_and_allows_audited_deactivation(
        self,
        db_session: AsyncSession,
    ) -> None:
        # 1) Email suppression normalizes mixed case + whitespace and extracts domain
        email_entry = await SuppressionService.create_suppression(
            db_session,
            email="  OptOut.Lead@BlockedCo.COM  ",
            reason="Recipient requested opt-out",
            source="manual",
            actor_id="operator",
            correlation_id="corr-supp-01",
            commit=True,
        )
        assert email_entry.email_normalized == "optout.lead@blockedco.com"
        assert email_entry.domain == "blockedco.com"
        assert email_entry.active is True

        blocked_email, match_email = await SuppressionService.is_suppressed(
            db_session, email="OPTOUT.LEAD@blockedco.com"
        )
        assert blocked_email is True
        assert match_email is not None
        assert match_email.id == email_entry.id

        # Duplicate active email suppression raises ConflictError
        with pytest.raises(ConflictError):
            await SuppressionService.create_suppression(
                db_session,
                email="optout.lead@blockedco.com",
                reason="Duplicate suppression",
            )

        # 2) Domain-wide suppression blocks any address on that domain
        domain_entry = await SuppressionService.create_suppression(
            db_session,
            domain="  @DoNotEmail.ORG. ",
            reason="Company-wide do-not-contact policy",
            source="manual",
            actor_id="operator",
            commit=True,
        )
        assert domain_entry.email_normalized is None
        assert domain_entry.domain == "donotemail.org"
        assert domain_entry.active is True

        blocked_dom, match_dom = await SuppressionService.is_suppressed(
            db_session, email="someone.else@donotemail.org"
        )
        assert blocked_dom is True
        assert match_dom is not None
        assert match_dom.id == domain_entry.id

        # 3) Contact discovery marks evidence-backed suppressed email as REJECTED (method='suppressed')
        source, job = await _seed_source_and_job(db_session, policy_status=PolicyStatus.APPROVED)
        raw_rec = RawRecord(
            source_id=source.id,
            external_id=job.external_id,
            source_url=job.canonical_url,
            content_hash=f"hash-{uuid.uuid4()}",
            payload_text="Contact optout.lead@blockedco.com for details.",
        )
        ev = JobEvidence(
            job_id=job.id,
            raw_record=raw_rec,
            evidence_type="raw_capture",
            field_name="description",
            quoted_text="Contact optout.lead@blockedco.com for details.",
            source_url=job.canonical_url,
        )
        db_session.add_all([raw_rec, ev])
        await db_session.flush()

        contacts = await ContactService.discover_and_persist_contacts(
            db_session,
            job,
            source=source,
            evidences=[ev],
            raw_records=[raw_rec],
            mx_resolver=lambda _: ["mx.blockedco.com"],
            commit=True,
        )
        assert len(contacts) == 1
        assert contacts[0].contact_status == ContactStatus.REJECTED
        assert contacts[0].verification_method == "suppressed"

        # 4) Controlled deactivation sets active=False, writes immutable AuditEvent, and unblocks
        deactivated = await SuppressionService.deactivate_suppression(
            db_session,
            email_entry.id,
            actor_id="operator",
            reason="Verified recipient opted back in via support ticket.",
            correlation_id="corr-supp-deact",
            commit=True,
        )
        assert deactivated.active is False

        # Re-check exact email: domain entry wasn't for blockedco.com? Wait: email_entry had domain="blockedco.com",
        # and once email_entry.active=False, neither email nor domain matches!
        still_blocked, match_after = await SuppressionService.is_suppressed(
            db_session, email="optout.lead@blockedco.com"
        )
        assert still_blocked is False
        assert match_after is None

        persisted_entry = await db_session.get(SuppressionEntry, email_entry.id)
        assert persisted_entry is not None
        assert persisted_entry.active is False

        audit_row = (
            await db_session.execute(
                select(AuditEvent).where(
                    AuditEvent.entity_type == "suppression_entry",
                    AuditEvent.entity_id == str(email_entry.id),
                    AuditEvent.action == "DEACTIVATE_SUPPRESSION",
                )
            )
        ).scalar_one_or_none()
        assert audit_row is not None
        assert audit_row.actor_id == "operator"
        assert audit_row.before_json["active"] is True
        assert audit_row.after_json["active"] is False
        assert audit_row.reason == "Verified recipient opted back in via support ticket."
        assert audit_row.correlation_id == "corr-supp-deact"
