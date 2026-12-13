"""Phase 6 integration tests (T030) for OutreachPolicyGate, Shadow/Approval send, ReplySync, Dashboard, Jobs Notes/Archive, and WorkerSettings."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from backend.apps.api.main import create_app
from backend.apps.worker import main as worker_main
from backend.apps.worker.main import (
    WorkerSettings,
    run_ai_batch_tick,
    run_deep_analysis_tick,
    run_discovery_tick,
    run_gmail_reply_sync_tick,
    run_retention_cleanup_tick,
)
from backend.core.config import Settings, get_settings
from backend.db.models import (
    AuditEvent,
    Capability,
    Contact,
    Job,
    JobAnalysis,
    JobEvidence,
    OutreachMessage,
    PriorityQueueItem,
    RawRecord,
    Source,
    SuppressionEntry,
)
from backend.db.models.enums import (
    AccessMethod,
    AnalysisKind,
    BudgetStatus,
    CapabilityLevel,
    ContactStatus,
    DemandType,
    DraftStatus,
    EngagementType,
    HiringStatus,
    JobLifecycleStatus,
    OutreachMode,
    PolicyStatus,
    RemoteStatus,
    ReplyStatus,
    SourceHealthStatus,
    SourceType,
)
from backend.db.session import get_session_factory
from backend.integrations.gemini.client import MockGeminiClient
from backend.integrations.gmail.client import MockGmailClient
from backend.integrations.source_adapters import ssrf
from backend.modules.analysis.schemas import OUTPUT_SCHEMA_VERSION
from backend.modules.contacts import validator as contact_validator
from backend.modules.outreach import service as outreach_service
from backend.modules.outreach.policy_gate import compute_approval_version_hash
from backend.modules.outreach.reply_sync import ReplySyncService
from backend.tests.conftest import (
    TEST_AUTH_SECRET_KEY,
    TEST_DATABASE_URL,
    TEST_OPERATOR_PASSWORD,
    TEST_OPERATOR_PASSWORD_HASH,
    TEST_OPERATOR_USERNAME,
    TEST_TOKEN_ENCRYPTION_KEY,
)


async def _seed_outreach_context(
    session: AsyncSession,
    *,
    recipient_email: str = "hiring@acme-client.example",
    job_title: str = "Remote FastAPI Webhook Contractor",
) -> tuple[Source, Job, Contact, JobEvidence, OutreachMessage]:
    source = Source(
        name=f"Approved Board {uuid.uuid4().hex[:6]}",
        source_type=SourceType.JOB_BOARD,
        base_url=f"https://board-{uuid.uuid4().hex[:6]}.example.org/jobs",
        access_method=AccessMethod.MANUAL_IMPORT,
        policy_status=PolicyStatus.APPROVED,
        policy_evidence_url="https://example.org/terms",
        policy_reviewed_by="operator",
        enabled=True,
        scan_interval_seconds=3600,
        health_status=SourceHealthStatus.HEALTHY,
    )
    session.add(source)
    await session.flush()

    job = Job(
        primary_source_id=source.id,
        external_id=f"ext-{uuid.uuid4().hex[:8]}",
        canonical_url=f"https://board.example.org/jobs/{uuid.uuid4()}",
        title=job_title,
        description=(
            "Short-term remote freelance contract to build a FastAPI webhook bridge, "
            "structured logging, and automated pytest coverage."
        ),
        demand_type=DemandType.ACTIVE,
        country_code="US",
        location_text="Remote (US)",
        remote_status=RemoteStatus.REMOTE,
        engagement_type=EngagementType.CONTRACT,
        duration_min_days=7,
        duration_max_days=21,
        budget_status=BudgetStatus.KNOWN,
        budget_min=Decimal("1500.00"),
        budget_max=Decimal("2500.00"),
        budget_currency="USD",
        hiring_status=HiringStatus.OPEN,
        availability_confidence=Decimal("0.920"),
        lifecycle_status=JobLifecycleStatus.CONTACT_READY,
        contact_status=ContactStatus.GMAIL_READY,
        dedupe_fingerprint=f"fp-{uuid.uuid4()}",
    )
    session.add(job)
    await session.flush()

    evidence = JobEvidence(
        job_id=job.id,
        evidence_type="raw_capture",
        field_name="description",
        quoted_text=f"Please email {recipient_email} to clarify webhook payload specs.",
        source_url=job.canonical_url,
    )
    contact = Contact(
        job_id=job.id,
        email_address=recipient_email,
        email_normalized=recipient_email.strip().lower(),
        contact_name="Taylor",
        contact_role="Engineering Lead",
        contact_type="business",
        contact_status=ContactStatus.GMAIL_READY,
        evidence_url=job.canonical_url,
        evidence_text=f"Please email {recipient_email} to clarify webhook payload specs.",
        verification_method="evidence_plus_mx",
    )
    session.add_all([evidence, contact])
    await session.flush()

    subject = "Question regarding FastAPI webhook bridge scope"
    body_text = (
        "Hi Taylor,\n\nI reviewed your FastAPI webhook bridge post and noticed you are "
        "looking for structured logging and pytest coverage. Happy to clarify payload details."
    )
    draft = OutreachMessage(
        job_id=job.id,
        contact_id=contact.id,
        provider="gmail",
        language="en",
        subject=subject,
        body_text=body_text,
        draft_status=DraftStatus.DRAFT,
        sending_mode_at_creation=OutreachMode.SHADOW,
        approval_status="PENDING",
        approval_version_hash=compute_approval_version_hash(
            subject, body_text, contact.email_normalized
        ),
        evidence_ids_json=[str(evidence.id)],
        template_version="outreach-draft-prompt.v1",
    )
    session.add(draft)
    await session.commit()
    await session.refresh(draft)
    return source, job, contact, evidence, draft


@pytest_asyncio.fixture
async def approval_context(
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[AsyncClient, dict[str, str], Settings, MockGmailClient]:
    """Spin up an API client configured for Gate C Approval Mode with MockGmailClient."""
    approval_settings = Settings(
        _env_file=None,
        app_env="local",
        database_url=TEST_DATABASE_URL,
        redis_url="redis://localhost:6379/15",
        auth_secret_key=TEST_AUTH_SECRET_KEY,
        token_encryption_key=TEST_TOKEN_ENCRYPTION_KEY,
        operator_username=TEST_OPERATOR_USERNAME,
        operator_password_hash=TEST_OPERATOR_PASSWORD_HASH,
        operator_password="",
        outreach_mode="approval",
        gmail_mcp_allow_send=True,
        outreach_global_pause=False,
        gmail_sender_email="ops@example.org",
        discovery_pause=False,
        ai_pause=False,
    )
    mock_gmail = MockGmailClient(healthy=True, sender_email="ops@example.org")
    monkeypatch.setattr(
        outreach_service.GoogleGmailClient,
        "from_settings",
        staticmethod(lambda _cfg=None: mock_gmail),
    )

    fastapi_app: FastAPI = create_app(custom_settings=approval_settings)
    fastapi_app.dependency_overrides[get_settings] = lambda: approval_settings
    transport = ASGITransport(app=fastapi_app)
    try:
        async with AsyncClient(transport=transport, base_url="http://testserver") as async_client:
            login_resp = await async_client.post(
                "/api/v1/auth/login",
                json={
                    "username": TEST_OPERATOR_USERNAME,
                    "password": TEST_OPERATOR_PASSWORD,
                },
            )
            assert login_resp.status_code == 200
            token = login_resp.json()["data"]["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            # Unlock DB system_settings from seeded Shadow Mode defaults into Approval Mode
            patch_resp = await async_client.patch(
                "/api/v1/settings",
                headers=headers,
                json={
                    "outreach_mode": "approval",
                    "outreach_global_pause": False,
                    "reason": "Enable Gate C Approval Mode for integration test",
                },
            )
            assert patch_resp.status_code == 200
            assert patch_resp.json()["data"]["outreach_mode"] == "approval"
            assert patch_resp.json()["data"]["effective_send_enabled"] is True

            yield async_client, headers, approval_settings, mock_gmail
    finally:
        fastapi_app.dependency_overrides.clear()


class TestShadowAndApprovalOutreachFlow:
    """Verify Shadow Mode fail-closed send blocking, edit invalidation, Approval send, idempotency, and suppression."""

    async def test_shadow_mode_send_always_returns_403_and_logs_audit_event(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
        db_session: AsyncSession,
    ) -> None:
        _, _, _, _, draft = await _seed_outreach_context(db_session)
        draft_id = draft.id

        # Even if draft is explicitly approved in Shadow Mode, send MUST fail closed with 403
        approve_resp = await client.post(
            f"/api/v1/outreach/drafts/{draft_id}/approve",
            headers=auth_headers,
            json={"reason": "Approved for Shadow Mode inspection"},
        )
        assert approve_resp.status_code == 200
        assert approve_resp.json()["data"]["draft_status"] == "APPROVED"

        send_resp = await client.post(
            f"/api/v1/outreach/drafts/{draft_id}/send",
            headers={
                **auth_headers,
                "Idempotency-Key": "shadow-send-001",
                "X-Correlation-ID": "corr-shadow-send",
            },
        )
        assert send_resp.status_code == 403
        err = send_resp.json()["error"]
        assert err["code"] == "SEND_BLOCKED"
        assert err["details"]["effective_mode"] == "SHADOW"

        db_session.expire_all()
        persisted = await db_session.get(OutreachMessage, draft_id)
        assert persisted is not None
        assert persisted.draft_status == DraftStatus.APPROVED
        assert persisted.sent_at is None
        assert persisted.provider_message_id is None

        audit_row = (
            await db_session.execute(
                select(AuditEvent).where(
                    AuditEvent.entity_type == "outreach_message",
                    AuditEvent.entity_id == str(draft_id),
                    AuditEvent.action == "OUTREACH_SEND_BLOCKED",
                )
            )
        ).scalar_one_or_none()
        assert audit_row is not None
        assert audit_row.correlation_id == "corr-shadow-send"

        events_resp = await client.get(
            "/api/v1/outreach/events",
            headers=auth_headers,
            params={"draft_id": str(draft_id)},
        )
        assert events_resp.status_code == 200
        event_types = [ev["event_type"] for ev in events_resp.json()["data"]]
        assert "OUTREACH_SEND_BLOCKED" in event_types

    async def test_editing_approved_draft_invalidates_approval_to_draft_and_blocks_send_until_reapproved(
        self,
        approval_context: tuple[AsyncClient, dict[str, str], Settings, MockGmailClient],
        db_session: AsyncSession,
    ) -> None:
        async_client, headers, _, mock_gmail = approval_context
        _, _, _, _, draft = await _seed_outreach_context(db_session)

        approve_resp = await async_client.post(
            f"/api/v1/outreach/drafts/{draft.id}/approve",
            headers=headers,
            json={"reason": "Initial approval"},
        )
        assert approve_resp.status_code == 200
        initial_hash = approve_resp.json()["data"]["approval_version_hash"]
        assert approve_resp.json()["data"]["draft_status"] == "APPROVED"
        assert approve_resp.json()["data"]["approval_status"] == "APPROVED"
        assert initial_hash

        # Edit subject/body -> invalidates approval back to DRAFT
        edit_resp = await async_client.patch(
            f"/api/v1/outreach/drafts/{draft.id}",
            headers=headers,
            json={
                "subject": "Updated question on FastAPI webhook retries",
                "body_text": (
                    "Hi Taylor,\n\nQuick follow-up question on the FastAPI webhook retry "
                    "requirements and expected test suite scope."
                ),
            },
        )
        assert edit_resp.status_code == 200
        edited_data = edit_resp.json()["data"]
        assert edited_data["draft_status"] == "DRAFT"
        assert edited_data["approval_status"] == "PENDING"
        assert edited_data["approved_by"] is None
        assert edited_data["approved_at"] is None
        assert edited_data["approval_version_hash"] != initial_hash

        # Send MUST fail with 403 SEND_BLOCKED while un-reapproved
        blocked_send = await async_client.post(
            f"/api/v1/outreach/drafts/{draft.id}/send",
            headers={**headers, "Idempotency-Key": "edit-invalidation-001"},
        )
        assert blocked_send.status_code == 403
        assert blocked_send.json()["error"]["code"] == "SEND_BLOCKED"
        assert mock_gmail.sent_requests == []

        # Re-approve and send succeeds
        reapprove_resp = await async_client.post(
            f"/api/v1/outreach/drafts/{draft.id}/approve",
            headers=headers,
            json={"reason": "Re-approved after edit"},
        )
        assert reapprove_resp.status_code == 200
        assert reapprove_resp.json()["data"]["draft_status"] == "APPROVED"

        ok_send = await async_client.post(
            f"/api/v1/outreach/drafts/{draft.id}/send",
            headers={**headers, "Idempotency-Key": "edit-invalidation-002"},
        )
        assert ok_send.status_code == 200
        assert ok_send.json()["data"]["draft_status"] == "SENT"
        assert len(mock_gmail.sent_requests) == 1

    async def test_approval_mode_send_persists_provider_ids_and_enforces_idempotency(
        self,
        approval_context: tuple[AsyncClient, dict[str, str], Settings, MockGmailClient],
        db_session: AsyncSession,
    ) -> None:
        async_client, headers, _, mock_gmail = approval_context
        _, _, _, _, draft1 = await _seed_outreach_context(
            db_session, recipient_email="lead1@client-alpha.example"
        )
        _, _, _, _, draft2 = await _seed_outreach_context(
            db_session, recipient_email="lead2@client-beta.example"
        )

        # Missing Idempotency-Key fails at boundary with 422
        missing_key = await async_client.post(
            f"/api/v1/outreach/drafts/{draft1.id}/send",
            headers=headers,
        )
        assert missing_key.status_code == 422
        assert missing_key.json()["error"]["code"] == "VALIDATION_ERROR"

        assert (
            await async_client.post(
                f"/api/v1/outreach/drafts/{draft1.id}/approve",
                headers=headers,
                json={"reason": "Approve draft 1"},
            )
        ).status_code == 200
        assert (
            await async_client.post(
                f"/api/v1/outreach/drafts/{draft2.id}/approve",
                headers=headers,
                json={"reason": "Approve draft 2"},
            )
        ).status_code == 200

        first_send = await async_client.post(
            f"/api/v1/outreach/drafts/{draft1.id}/send",
            headers={**headers, "Idempotency-Key": "send-alpha-001"},
        )
        assert first_send.status_code == 200
        sent_data = first_send.json()["data"]
        assert sent_data["draft_status"] == "SENT"
        assert sent_data["provider_message_id"] == "mock-msg-0001"
        assert sent_data["provider_thread_id"] == "mock-thread-0001"
        assert sent_data["sent_at"] is not None
        assert sent_data["next_follow_up_at"] is not None
        assert len(mock_gmail.sent_requests) == 1
        assert mock_gmail.sent_requests[0].to_email == "lead1@client-alpha.example"

        # Idempotent replay with same Idempotency-Key on same draft returns 200 without resending
        replay_send = await async_client.post(
            f"/api/v1/outreach/drafts/{draft1.id}/send",
            headers={**headers, "Idempotency-Key": "send-alpha-001"},
        )
        assert replay_send.status_code == 200
        assert replay_send.json()["data"]["provider_message_id"] == "mock-msg-0001"
        assert len(mock_gmail.sent_requests) == 1

        # Re-sending same SENT draft with a new Idempotency-Key fails with 409 CONFLICT
        new_key_conflict = await async_client.post(
            f"/api/v1/outreach/drafts/{draft1.id}/send",
            headers={**headers, "Idempotency-Key": "send-alpha-002"},
        )
        assert new_key_conflict.status_code == 409
        assert new_key_conflict.json()["error"]["code"] == "CONFLICT"
        assert len(mock_gmail.sent_requests) == 1

        # Reusing an already-consumed Idempotency-Key on a different draft fails with 409 CONFLICT
        cross_draft_conflict = await async_client.post(
            f"/api/v1/outreach/drafts/{draft2.id}/send",
            headers={**headers, "Idempotency-Key": "send-alpha-001"},
        )
        assert cross_draft_conflict.status_code == 409
        assert cross_draft_conflict.json()["error"]["code"] == "CONFLICT"
        assert len(mock_gmail.sent_requests) == 1

    async def test_suppressed_recipient_blocks_send_with_403(
        self,
        approval_context: tuple[AsyncClient, dict[str, str], Settings, MockGmailClient],
        db_session: AsyncSession,
    ) -> None:
        async_client, headers, _, mock_gmail = approval_context
        _, _, _, _, draft = await _seed_outreach_context(
            db_session, recipient_email="blocked.user@suppressed-co.example"
        )

        assert (
            await async_client.post(
                f"/api/v1/outreach/drafts/{draft.id}/approve",
                headers=headers,
                json={"reason": "Approve before suppression check"},
            )
        ).status_code == 200

        supp_resp = await async_client.post(
            "/api/v1/suppressions",
            headers=headers,
            json={
                "email": "blocked.user@suppressed-co.example",
                "reason": "Recipient previously opted out",
                "source": "manual",
            },
        )
        assert supp_resp.status_code == 201

        send_resp = await async_client.post(
            f"/api/v1/outreach/drafts/{draft.id}/send",
            headers={**headers, "Idempotency-Key": "suppressed-send-001"},
        )
        assert send_resp.status_code == 403
        err = send_resp.json()["error"]
        assert err["code"] == "SEND_BLOCKED"
        gate_map = {g["gate_key"]: g["passed"] for g in err["details"]["policy_gates"]}
        assert gate_map["not_suppressed"] is False
        assert mock_gmail.sent_requests == []


class TestReplySyncDashboardJobsAndWorker:
    """Verify ReplySyncService, dashboard DRAFT vs SENT separation, job notes/archive, and WorkerSettings ticks."""

    async def test_reply_sync_stops_follow_up_and_opt_out_adds_suppression(
        self,
        approval_context: tuple[AsyncClient, dict[str, str], Settings, MockGmailClient],
        db_session: AsyncSession,
    ) -> None:
        async_client, headers, approval_settings, mock_gmail = approval_context
        _, _, contact_pos, _, draft_pos = await _seed_outreach_context(
            db_session, recipient_email="interested@client-one.example"
        )
        _, _, contact_opt, _, draft_opt = await _seed_outreach_context(
            db_session, recipient_email="optout@client-two.example"
        )

        draft_pos_id = draft_pos.id
        draft_opt_id = draft_opt.id
        pos_email = contact_pos.email_normalized or ""
        opt_email = contact_opt.email_normalized or ""

        for idx, draft_id in enumerate((draft_pos_id, draft_opt_id), start=1):
            assert (
                await async_client.post(
                    f"/api/v1/outreach/drafts/{draft_id}/approve",
                    headers=headers,
                    json={"reason": "Approve for reply sync test"},
                )
            ).status_code == 200
            assert (
                await async_client.post(
                    f"/api/v1/outreach/drafts/{draft_id}/send",
                    headers={**headers, "Idempotency-Key": f"reply-sync-send-{idx}"},
                )
            ).status_code == 200

        db_session.expire_all()
        sent_pos = await db_session.get(OutreachMessage, draft_pos_id)
        sent_opt = await db_session.get(OutreachMessage, draft_opt_id)
        assert sent_pos is not None and sent_pos.provider_thread_id
        assert sent_opt is not None and sent_opt.provider_thread_id
        assert sent_pos.next_follow_up_at is not None
        assert sent_opt.next_follow_up_at is not None

        mock_gmail.add_thread_reply(
            sent_pos.provider_thread_id,
            sender_email=pos_email,
            body_text="Sounds good! Happy to chat and schedule a call next week.",
        )
        mock_gmail.add_thread_reply(
            sent_opt.provider_thread_id,
            sender_email=opt_email,
            body_text="Please unsubscribe and do not contact me again.",
        )

        sync_summary = await ReplySyncService.sync_all_sent_threads(
            db_session,
            mock_gmail,
            settings=approval_settings,
            commit=True,
        )
        assert sync_summary.threads_checked == 2
        assert sync_summary.replies_detected == 2
        assert sync_summary.follow_ups_cancelled == 2
        assert sync_summary.opt_outs_suppressed == 1
        assert sync_summary.errors == []

        await db_session.refresh(sent_pos)
        await db_session.refresh(sent_opt)
        assert sent_pos.reply_status == ReplyStatus.POSITIVE
        assert sent_pos.next_follow_up_at is None
        assert sent_opt.reply_status == ReplyStatus.OPT_OUT
        assert sent_opt.next_follow_up_at is None

        supp_row = (
            await db_session.execute(
                select(SuppressionEntry).where(
                    SuppressionEntry.email_normalized == "optout@client-two.example",
                    SuppressionEntry.active.is_(True),
                )
            )
        ).scalar_one_or_none()
        assert supp_row is not None
        assert supp_row.source == "reply_sync"

    async def test_dashboard_summary_and_funnel_separate_drafts_from_sent_and_job_notes_archive(
        self,
        approval_context: tuple[AsyncClient, dict[str, str], Settings, MockGmailClient],
        db_session: AsyncSession,
    ) -> None:
        async_client, headers, _, _ = approval_context
        _, job1, _, _, draft_sent = await _seed_outreach_context(
            db_session, recipient_email="sent@client-dash.example"
        )
        _, job2, _, _, draft_unsent = await _seed_outreach_context(
            db_session, recipient_email="draft@client-dash.example"
        )

        # Send only draft_sent; leave draft_unsent in DRAFT
        assert (
            await async_client.post(
                f"/api/v1/outreach/drafts/{draft_sent.id}/approve",
                headers=headers,
                json={"reason": "Approve 1 of 2 drafts"},
            )
        ).status_code == 200
        assert (
            await async_client.post(
                f"/api/v1/outreach/drafts/{draft_sent.id}/send",
                headers={**headers, "Idempotency-Key": "dash-sep-001"},
            )
        ).status_code == 200
        assert draft_unsent.draft_status == DraftStatus.DRAFT

        summary_resp = await async_client.get(
            "/api/v1/dashboard/summary",
            headers=headers,
            params={"range": "7d"},
        )
        assert summary_resp.status_code == 200
        summary_data = summary_resp.json()["data"]
        assert summary_data["drafts_created"] == 2
        assert summary_data["emails_sent"] == 1
        assert summary_data["gmail_ready_jobs"] == 2

        funnel_resp = await async_client.get(
            "/api/v1/dashboard/funnel",
            headers=headers,
            params={"range": "7d"},
        )
        assert funnel_resp.status_code == 200
        funnel_data = funnel_resp.json()["data"]
        assert funnel_data["drafts_created"] == 2
        assert funnel_data["emails_sent"] == 1
        stage_counts = {stage["key"]: stage["count"] for stage in funnel_data["stages"]}
        assert stage_counts["drafts_created"] == 2
        assert stage_counts["emails_sent"] == 1

        # Job notes create + list
        note_create = await async_client.post(
            f"/api/v1/jobs/{job1.id}/notes",
            headers=headers,
            json={"note_text": "Confirmed client expects async webhook retries."},
        )
        assert note_create.status_code == 201
        note_id = note_create.json()["data"]["id"]
        assert note_create.json()["data"]["author"] == TEST_OPERATOR_USERNAME

        notes_list = await async_client.get(
            f"/api/v1/jobs/{job1.id}/notes",
            headers=headers,
        )
        assert notes_list.status_code == 200
        assert len(notes_list.json()["data"]) == 1
        assert notes_list.json()["data"][0]["id"] == note_id

        # Job archive + duplicate archive conflict
        archive_resp = await async_client.post(
            f"/api/v1/jobs/{job2.id}/archive",
            headers=headers,
            json={"reason": "No longer pursuing this lead."},
        )
        assert archive_resp.status_code == 200
        assert archive_resp.json()["data"]["lifecycle_status"] == "ARCHIVED"

        archive_again = await async_client.post(
            f"/api/v1/jobs/{job2.id}/archive",
            headers=headers,
            json={"reason": "Duplicate archive"},
        )
        assert archive_again.status_code == 409
        assert archive_again.json()["error"]["code"] == "CONFLICT"

    async def test_worker_settings_tasks_execute_cleanly_with_test_doubles(
        self,
        db_engine: AsyncEngine,
        db_session: AsyncSession,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        registered_names = {fn.__name__ for fn in WorkerSettings.functions}
        assert {
            "worker_heartbeat",
            "run_discovery_tick",
            "run_ai_batch_tick",
            "run_deep_analysis_tick",
            "run_gmail_reply_sync_tick",
            "run_retention_cleanup_tick",
        }.issubset(registered_names)

        class _FakeRedisWrapper:
            def __init__(self) -> None:
                self.calls: list[tuple[str, str, int | None]] = []

            async def set(self, key: str, value: str, ex: int | None = None) -> None:
                self.calls.append((key, value, ex))

        worker_cfg = Settings(
            _env_file=None,
            app_env="local",
            database_url=TEST_DATABASE_URL,
            redis_url="redis://localhost:6379/15",
            auth_secret_key=TEST_AUTH_SECRET_KEY,
            token_encryption_key=TEST_TOKEN_ENCRYPTION_KEY,
            operator_username=TEST_OPERATOR_USERNAME,
            operator_password_hash=TEST_OPERATOR_PASSWORD_HASH,
            gemini_api_key="test-mock-gemini-key-0001",
            gmail_sender_email="ops@example.org",
            discovery_pause=False,
            ai_pause=False,
        )
        fake_redis = _FakeRedisWrapper()
        ctx: dict[str, Any] = {"settings": worker_cfg, "redis_wrapper": fake_redis}

        monkeypatch.setattr(ssrf, "_default_dns_resolver", lambda _host: ["93.184.216.34"])
        monkeypatch.setattr(
            contact_validator,
            "default_mx_resolver",
            lambda dom: [f"mx.{dom}"],
        )

        # 1) Discovery tick with MockFixtureAdapter source
        fixture_url = f"https://fixtures.example.org/jobs/w-{uuid.uuid4().hex[:6]}"
        src = Source(
            name=f"Worker Fixture Source {uuid.uuid4().hex[:6]}",
            source_type=SourceType.JOB_BOARD,
            base_url="https://fixtures.example.org/feed",
            access_method=AccessMethod.MANUAL_IMPORT,
            policy_status=PolicyStatus.APPROVED,
            policy_evidence_url="https://fixtures.example.org/terms",
            policy_reviewed_by="operator",
            enabled=True,
            scan_interval_seconds=3600,
            health_status=SourceHealthStatus.HEALTHY,
            config_json={
                "adapter": "mock_fixture",
                "items": [
                    {
                        "id": f"worker-item-{uuid.uuid4().hex[:6]}",
                        "url": fixture_url,
                        "title": "Remote FastAPI Webhook Freelance Project",
                        "description": (
                            "Looking for a remote freelance FastAPI contractor for a 2-week "
                            "webhook integration project. Contact dev@worker-client.example."
                        ),
                        "location": "United States",
                        "metadata": {"country_code": "US", "budget_min": 1200, "budget_max": 1800, "budget_currency": "USD"},
                    }
                ],
            },
        )
        db_session.add(src)
        await db_session.flush()

        # Seed a PREFILTERED Job + RawRecord + JobEvidence for AI batch & deep analysis ticks
        prefiltered_job = Job(
            primary_source_id=src.id,
            external_id=f"worker-job-{uuid.uuid4().hex[:6]}",
            canonical_url=fixture_url,
            title="Remote FastAPI Webhook Freelance Project",
            description=(
                "Looking for a remote freelance FastAPI contractor for a 2-week "
                "webhook integration project. Contact dev@worker-client.example."
            ),
            demand_type=DemandType.ACTIVE,
            country_code="US",
            location_text="United States",
            remote_status=RemoteStatus.REMOTE,
            engagement_type=EngagementType.FREELANCE,
            duration_min_days=7,
            duration_max_days=14,
            budget_status=BudgetStatus.KNOWN,
            budget_min=Decimal("1200.00"),
            budget_max=Decimal("1800.00"),
            budget_currency="USD",
            hiring_status=HiringStatus.OPEN,
            availability_confidence=Decimal("0.920"),
            lifecycle_status=JobLifecycleStatus.PREFILTERED,
            dedupe_fingerprint=f"fp-worker-{uuid.uuid4()}",
        )
        db_session.add(prefiltered_job)
        await db_session.flush()

        # Also seed expired vs fresh RawRecords for retention cleanup check
        now = datetime.now(timezone.utc)
        expired_raw = RawRecord(
            source_id=src.id,
            source_url="https://fixtures.example.org/expired",
            content_hash=f"exp-{uuid.uuid4()}",
            payload_text="expired payload",
            retention_expires_at=now - timedelta(days=1),
        )
        active_raw = RawRecord(
            source_id=src.id,
            external_id=prefiltered_job.external_id,
            source_url=fixture_url,
            content_hash=f"act-{uuid.uuid4()}",
            payload_text="Contact dev@worker-client.example for webhook specs.",
            retention_expires_at=now + timedelta(days=15),
        )
        db_session.add_all([expired_raw, active_raw])
        await db_session.flush()

        ev = JobEvidence(
            job_id=prefiltered_job.id,
            raw_record_id=active_raw.id,
            evidence_type="raw_capture",
            field_name="description",
            quoted_text="Contact dev@worker-client.example for webhook specs.",
            source_url=fixture_url,
        )
        db_session.add(ev)
        await db_session.commit()

        src_id = src.id
        prefiltered_job_id = prefiltered_job.id
        expired_raw_id = expired_raw.id
        active_raw_id = active_raw.id

        disc_res = await run_discovery_tick(ctx)
        assert disc_res == {"status": "ok", "sources_scanned": 1, "errors": 0}

        # Verify discovery captured the fixture RawRecord and prefiltered job is ready
        factory = get_session_factory()
        async with factory() as verify_sess:
            raw_rows = (
                await verify_sess.execute(
                    select(RawRecord).where(RawRecord.source_id == src_id)
                )
            ).scalars().all()
            assert len(raw_rows) >= 3  # expired_raw + active_raw + discovery captured item

            discovered_job = await verify_sess.get(Job, prefiltered_job_id)
            assert discovered_job is not None
            assert discovered_job.lifecycle_status == JobLifecycleStatus.PREFILTERED
            cap = (
                await verify_sess.execute(
                    select(Capability).where(Capability.level == CapabilityLevel.L1_PROVEN).limit(1)
                )
            ).scalar_one()
            ev_rows = (
                await verify_sess.execute(
                    select(JobEvidence).where(JobEvidence.job_id == discovered_job.id)
                )
            ).scalars().all()
            ev_ids = [str(row.id) for row in ev_rows]

        # 2) AI Batch tick with MockGeminiClient -> scores and enqueues PRIORITY/REVIEW
        batch_gemini = MockGeminiClient(
            responses=[
                {
                    "schema_version": OUTPUT_SCHEMA_VERSION,
                    "results": [
                        {
                            "job_id": str(discovered_job.id),
                            "demand_type": "active",
                            "required_skills": [
                                {"name": "FastAPI", "importance": "required", "evidence_ids": ev_ids[:1]}
                            ],
                            "deliverables": ["Webhook receiver", "Logging", "Tests"],
                            "engagement_type": "freelance",
                            "remote_status": "remote",
                            "duration": {"min_days": 7, "max_days": 14, "confidence": 0.9},
                            "budget": {"status": "known", "min": 1200, "max": 1800, "currency": "USD"},
                            "capability_matches": [
                                {"capability_id": str(cap.id), "fit": "strong"}
                            ],
                            "risks": [],
                            "missing_information": [],
                            "confidence": 0.92,
                            "evidence_ids": ev_ids[:1],
                        }
                    ],
                }
            ]
        )
        monkeypatch.setattr(worker_main, "GoogleGenAIClient", lambda settings=None: batch_gemini)

        batch_res = await run_ai_batch_tick(ctx)
        assert batch_res == {"status": "ok", "succeeded": 1, "ai_failed": 0}

        # 3) Deep Analysis tick with MockGeminiClient -> DeepAnalysis + Contact discovery
        deep_gemini = MockGeminiClient(
            responses=[
                {
                    "schema_version": "deep-analysis-output.v1",
                    "deliverables_summary": "Async FastAPI webhook receiver and tests.",
                    "implementation_scope": "Endpoint, validation, and unit tests.",
                    "skill_gaps": [],
                    "delivery_risks": ["Payload schema clarification"],
                    "clarification_questions": ["What webhook retry headers are used?"],
                    "recommended_action": "pursue",
                    "proposal_outline": "1. Confirm payload schema.\n2. Implement and test.",
                    "confidence": 0.9,
                    "evidence_ids": ev_ids[:1],
                }
            ]
        )
        monkeypatch.setattr(worker_main, "GoogleGenAIClient", lambda settings=None: deep_gemini)

        deep_res = await run_deep_analysis_tick(ctx)
        assert deep_res == {"status": "ok", "analyzed": 1}

        async with factory() as verify_sess:
            pq = (
                await verify_sess.execute(
                    select(PriorityQueueItem).where(PriorityQueueItem.job_id == discovered_job.id)
                )
            ).scalar_one()
            assert pq.status == "COMPLETED"
            deep_row = (
                await verify_sess.execute(
                    select(JobAnalysis).where(
                        JobAnalysis.job_id == discovered_job.id,
                        JobAnalysis.analysis_kind == AnalysisKind.DEEP_ANALYSIS,
                    )
                )
            ).scalar_one_or_none()
            assert deep_row is not None
            contacts = (
                await verify_sess.execute(
                    select(Contact).where(Contact.job_id == discovered_job.id)
                )
            ).scalars().all()
            assert any(
                c.email_normalized == "dev@worker-client.example"
                and c.contact_status == ContactStatus.GMAIL_READY
                for c in contacts
            )

        # 4) Gmail reply sync tick with MockGmailClient
        worker_gmail = MockGmailClient(sender_email="ops@example.org")
        monkeypatch.setattr(
            worker_main.GoogleGmailClient,
            "from_settings",
            staticmethod(lambda _cfg=None: worker_gmail),
        )
        reply_res = await run_gmail_reply_sync_tick(ctx)
        assert reply_res == {
            "status": "ok",
            "threads_checked": 0,
            "replies_detected": 0,
            "opt_outs_suppressed": 0,
            "follow_ups_cancelled": 0,
        }

        # 5) Retention cleanup tick deletes expired RawRecord and keeps active RawRecord
        cleanup_res = await run_retention_cleanup_tick(ctx)
        assert cleanup_res == {"status": "ok", "deleted_raw_records": 1}

        async with factory() as verify_sess:
            assert await verify_sess.get(RawRecord, expired_raw_id) is None
            assert await verify_sess.get(RawRecord, active_raw_id) is not None

        assert len(fake_redis.calls) >= 5
