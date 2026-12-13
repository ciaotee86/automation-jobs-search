"""Outreach draft lifecycle service, fail-closed send orchestration, and pause control."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings, get_settings
from backend.core.errors import (
    ConflictError,
    NotFoundError,
    PolicyViolationError,
    SendBlockedError,
    ValidationFailedError,
)
from backend.core.logging import get_logger, redact_string
from backend.db.base import utc_now
from backend.db.models.enums import ContactStatus, DraftStatus, OutreachMode, ReplyStatus
from backend.db.models.job import Job, JobEvidence
from backend.db.models.operations import AuditEvent, SystemSetting
from backend.db.models.outreach import Contact, OutreachMessage
from backend.db.models.source import Source
from backend.integrations.gmail.client import (
    GmailClient,
    GmailSendRequest,
    GoogleGmailClient,
)
from backend.modules.audit.service import record_audit_event
from backend.modules.contacts.suppression import normalize_email
from backend.modules.outreach.drafter import find_forbidden_draft_claims
from backend.modules.outreach.policy_gate import (
    OutreachPolicyGate,
    PolicyGateEvaluation,
    compute_approval_version_hash,
)
from backend.modules.queueing.redis_client import RedisClientWrapper, get_redis_wrapper

logger = get_logger(__name__)


class _OutreachSendLockManager:
    """Per-draft lock (`outreach_send:{draft_id}`) via Redis SET NX EX + local asyncio fallback."""

    def __init__(self, *, default_ttl_seconds: int = 60) -> None:
        self.default_ttl_seconds = max(10, int(default_ttl_seconds))
        self._local_locks: dict[tuple[int, str], asyncio.Lock] = {}

    @asynccontextmanager
    async def lock(
        self,
        draft_id: uuid.UUID,
        *,
        redis_wrapper: RedisClientWrapper | None = None,
        ttl_seconds: int | None = None,
    ) -> AsyncIterator[str]:
        lock_key = f"outreach_send:{draft_id}"
        ttl = max(10, int(ttl_seconds or self.default_ttl_seconds))
        loop_key = (id(asyncio.get_running_loop()), str(draft_id))
        local_lock = self._local_locks.get(loop_key)
        if local_lock is None:
            local_lock = asyncio.Lock()
            self._local_locks[loop_key] = local_lock

        async with local_lock:
            token = str(uuid.uuid4())
            backend = "memory"
            wrapper = redis_wrapper or get_redis_wrapper()
            if hasattr(wrapper, "set_nx_ex") and hasattr(wrapper, "delete"):
                try:
                    acquired = await asyncio.wait_for(
                        wrapper.set_nx_ex(lock_key, token, ttl),
                        timeout=0.35,
                    )
                    if not acquired:
                        raise ConflictError(
                            f"Outreach send already in progress for draft {draft_id}.",
                            details={"draft_id": str(draft_id), "lock_key": lock_key},
                        )
                    backend = "redis"
                except ConflictError:
                    raise
                except (RedisError, OSError, TimeoutError, AttributeError) as exc:
                    logger.warning(
                        "Redis outreach send lock unavailable; using local asyncio fallback lock",
                        extra={"draft_id": str(draft_id), "error_type": type(exc).__name__},
                    )
            try:
                yield backend
            finally:
                if backend == "redis":
                    try:
                        current = await asyncio.wait_for(wrapper.get(lock_key), timeout=0.35)
                        if current == token:
                            await asyncio.wait_for(wrapper.delete(lock_key), timeout=0.35)
                    except (RedisError, OSError, TimeoutError, AttributeError):
                        pass

        if not local_lock.locked() and not getattr(local_lock, "_waiters", None):
            self._local_locks.pop(loop_key, None)


_SEND_LOCK_MANAGER = _OutreachSendLockManager()


def _extract_val(raw: Any) -> Any:
    if isinstance(raw, dict) and "value" in raw and len(raw) == 1:
        return raw["value"]
    return raw


class OutreachService:
    """Manages outreach drafts, approval hash invalidation, fail-closed sends, and events."""

    @staticmethod
    async def list_drafts(
        session: AsyncSession,
        *,
        tab: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> tuple[list[OutreachMessage], int]:
        stmt = select(OutreachMessage)
        count_stmt = select(func.count()).select_from(OutreachMessage)

        if status and status.strip():
            try:
                st = DraftStatus(status.strip().upper())
            except ValueError as exc:
                raise ValidationFailedError(
                    f"Invalid outreach draft status {status!r}."
                ) from exc
            stmt = stmt.where(OutreachMessage.draft_status == st)
            count_stmt = count_stmt.where(OutreachMessage.draft_status == st)
        elif tab and tab.strip():
            normalized_tab = tab.strip().lower()
            if normalized_tab == "drafts":
                cond = OutreachMessage.draft_status == DraftStatus.DRAFT
            elif normalized_tab == "pending_approval":
                cond = OutreachMessage.draft_status == DraftStatus.PENDING_APPROVAL
            elif normalized_tab == "approved":
                cond = OutreachMessage.draft_status == DraftStatus.APPROVED
            elif normalized_tab == "sent":
                cond = OutreachMessage.draft_status == DraftStatus.SENT
            elif normalized_tab == "replies":
                cond = OutreachMessage.reply_status != ReplyStatus.NONE
            elif normalized_tab == "blocked":
                cond = OutreachMessage.draft_status.in_(
                    [DraftStatus.FAILED, DraftStatus.CANCELLED]
                )
            else:
                raise ValidationFailedError(f"Unsupported outreach tab filter {tab!r}.")
            stmt = stmt.where(cond)
            count_stmt = count_stmt.where(cond)

        total = int((await session.execute(count_stmt)).scalar_one() or 0)
        offset = max(0, (page - 1) * page_size)
        rows = list(
            (
                await session.execute(
                    stmt.order_by(OutreachMessage.created_at.desc())
                    .offset(offset)
                    .limit(page_size)
                )
            )
            .scalars()
            .all()
        )
        return rows, total

    @staticmethod
    async def get_draft(session: AsyncSession, draft_id: uuid.UUID) -> OutreachMessage:
        draft = await session.get(OutreachMessage, draft_id)
        if draft is None:
            raise NotFoundError(f"Outreach draft {draft_id} not found.")
        return draft

    @staticmethod
    async def build_draft_payloads(
        session: AsyncSession,
        drafts: list[OutreachMessage],
        *,
        settings: Settings | None = None,
        include_policy_gates: bool = True,
    ) -> list[dict[str, Any]]:
        """Batch-serialize OutreachMessage rows without N+1 queries."""
        if not drafts:
            return []

        job_ids = list({d.job_id for d in drafts if d.job_id is not None})
        contact_ids = list({d.contact_id for d in drafts if d.contact_id is not None})

        jobs_map: dict[uuid.UUID, Job] = {}
        if job_ids:
            job_rows = (
                await session.execute(select(Job).where(Job.id.in_(job_ids)))
            ).scalars().all()
            jobs_map = {j.id: j for j in job_rows}

        contacts_map: dict[uuid.UUID, Contact] = {}
        if contact_ids:
            contact_rows = (
                await session.execute(select(Contact).where(Contact.id.in_(contact_ids)))
            ).scalars().all()
            contacts_map = {c.id: c for c in contact_rows}

        source_ids = list(
            {j.primary_source_id for j in jobs_map.values() if j.primary_source_id is not None}
        )
        sources_map: dict[uuid.UUID, Source] = {}
        if source_ids:
            source_rows = (
                await session.execute(select(Source).where(Source.id.in_(source_ids)))
            ).scalars().all()
            sources_map = {s.id: s for s in source_rows}

        all_ev_uuids: list[uuid.UUID] = []
        seen_ev_uuids: set[uuid.UUID] = set()
        for draft in drafts:
            for eid in list(draft.evidence_ids_json or []):
                try:
                    ev_uuid = uuid.UUID(str(eid))
                except (ValueError, TypeError):
                    continue
                if ev_uuid not in seen_ev_uuids:
                    seen_ev_uuids.add(ev_uuid)
                    all_ev_uuids.append(ev_uuid)

        evidences_map: dict[uuid.UUID, JobEvidence] = {}
        if all_ev_uuids:
            ev_rows = (
                await session.execute(select(JobEvidence).where(JobEvidence.id.in_(all_ev_uuids)))
            ).scalars().all()
            evidences_map = {ev.id: ev for ev in ev_rows}

        db_map = (
            await OutreachPolicyGate._load_system_settings_map(session)
            if include_policy_gates
            else None
        )
        cfg = settings or get_settings()

        payloads: list[dict[str, Any]] = []
        for draft in drafts:
            job = jobs_map.get(draft.job_id)
            contact = contacts_map.get(draft.contact_id)
            source = sources_map.get(job.primary_source_id) if job is not None else None

            raw_ev_ids = list(draft.evidence_ids_json or [])
            evidences: list[dict[str, Any]] = []
            for eid in raw_ev_ids:
                try:
                    ev_uuid = uuid.UUID(str(eid))
                except (ValueError, TypeError):
                    continue
                ev = evidences_map.get(ev_uuid)
                if ev is not None:
                    evidences.append(
                        {
                            "id": str(ev.id),
                            "evidence_type": ev.evidence_type,
                            "field_name": ev.field_name,
                            "quoted_text": ev.quoted_text,
                            "source_url": ev.source_url,
                            "observed_at": ev.observed_at.isoformat(),
                            "confidence": float(ev.confidence),
                        }
                    )

            gate_checks: list[dict[str, Any]] | None = None
            if include_policy_gates:
                evaluation: PolicyGateEvaluation = await OutreachPolicyGate.evaluate(
                    session,
                    draft=draft,
                    job=job,
                    contact=contact,
                    source=source,
                    settings=cfg,
                    require_idempotency_key=False,
                    db_map=db_map,
                )
                gate_checks = evaluation.to_check_dicts()

            safe_last_error = (
                redact_string(draft.last_error, extra_secrets=cfg.iter_secret_values())
                if draft.last_error
                else None
            )

            payloads.append(
                {
                    "id": str(draft.id),
                    "job_id": str(draft.job_id),
                    "job_title": job.title if job is not None else None,
                    "contact_id": str(draft.contact_id),
                    "recipient_email": contact.email_address if contact is not None else None,
                    "contact_status": (
                        contact.contact_status.value if contact is not None else None
                    ),
                    "provider": draft.provider,
                    "language": draft.language,
                    "subject": draft.subject,
                    "body_text": draft.body_text,
                    "draft_status": draft.draft_status.value,
                    "sending_mode_at_creation": draft.sending_mode_at_creation.value,
                    "approval_status": draft.approval_status,
                    "approval_version_hash": draft.approval_version_hash,
                    "approved_by": draft.approved_by,
                    "approved_at": draft.approved_at.isoformat() if draft.approved_at else None,
                    "sent_at": draft.sent_at.isoformat() if draft.sent_at else None,
                    "provider_message_id": draft.provider_message_id,
                    "provider_thread_id": draft.provider_thread_id,
                    "reply_status": draft.reply_status.value,
                    "follow_up_count": int(draft.follow_up_count or 0),
                    "next_follow_up_at": (
                        draft.next_follow_up_at.isoformat() if draft.next_follow_up_at else None
                    ),
                    "evidence_ids": [str(eid) for eid in raw_ev_ids],
                    "evidence_snippets": evidences,
                    "template_version": draft.template_version,
                    "last_error": safe_last_error,
                    "policy_gates": gate_checks,
                    "created_at": draft.created_at.isoformat(),
                    "updated_at": draft.updated_at.isoformat() if draft.updated_at else None,
                }
            )
        return payloads

    @staticmethod
    async def build_draft_payload(
        session: AsyncSession,
        draft: OutreachMessage,
        *,
        settings: Settings | None = None,
        include_policy_gates: bool = True,
    ) -> dict[str, Any]:
        """Serialize an OutreachMessage into the canonical OutreachDraftRecord shape."""
        payloads = await OutreachService.build_draft_payloads(
            session,
            [draft],
            settings=settings,
            include_policy_gates=include_policy_gates,
        )
        return payloads[0]

    @staticmethod
    async def update_draft(
        session: AsyncSession,
        draft_id: uuid.UUID,
        *,
        subject: str,
        body_text: str,
        actor_id: str,
        correlation_id: str | None = None,
        commit: bool = False,
    ) -> OutreachMessage:
        """Edit draft subject/body, recompute SHA-256 hash, and invalidate prior APPROVED -> DRAFT."""
        draft = await OutreachService.get_draft(session, draft_id)
        if draft.draft_status == DraftStatus.SENT:
            raise ConflictError("Cannot edit a draft that has already been sent.")

        cleaned_subject = (subject or "").strip()
        cleaned_body = (body_text or "").strip()
        if len(cleaned_subject) < 3:
            raise ValidationFailedError("Draft subject must be at least 3 characters.")
        if len(cleaned_body) < 10:
            raise ValidationFailedError("Draft body_text must be at least 10 characters.")

        claim_violations = find_forbidden_draft_claims(cleaned_subject, cleaned_body)
        if claim_violations:
            raise ValidationFailedError(
                "Draft edit violated non-commitment / grounding rules: "
                + ", ".join(claim_violations),
                code="DRAFT_FORBIDDEN_CLAIMS",
                details={"violations": claim_violations},
            )

        contact = await session.get(Contact, draft.contact_id)
        recipient = (
            contact.email_normalized or contact.email_address
            if contact is not None
            else None
        )

        before_snapshot = {
            "draft_status": draft.draft_status.value,
            "approval_status": draft.approval_status,
            "approval_version_hash": draft.approval_version_hash,
            "approved_by": draft.approved_by,
        }

        new_hash = compute_approval_version_hash(
            cleaned_subject, cleaned_body, recipient
        )
        draft.subject = cleaned_subject
        draft.body_text = cleaned_body
        draft.approval_version_hash = new_hash
        draft.draft_status = DraftStatus.DRAFT
        draft.approval_status = "PENDING"
        draft.approved_by = None
        draft.approved_at = None
        draft.last_error = None

        await session.flush()
        await record_audit_event(
            session,
            actor_type="OPERATOR",
            actor_id=actor_id.strip() or "operator",
            action="OUTREACH_DRAFT_EDITED",
            entity_type="outreach_message",
            entity_id=str(draft.id),
            before_json=before_snapshot,
            after_json={
                "draft_status": draft.draft_status.value,
                "approval_status": draft.approval_status,
                "approval_version_hash": new_hash,
                "approval_invalidated": before_snapshot["draft_status"] == DraftStatus.APPROVED.value,
            },
            reason="Outreach draft edited; immutable approval hash recomputed and prior approval invalidated.",
            correlation_id=correlation_id,
        )

        if commit:
            await session.commit()
            await session.refresh(draft)
        return draft

    @staticmethod
    async def approve_draft(
        session: AsyncSession,
        draft_id: uuid.UUID,
        *,
        actor_id: str,
        reason: str | None = None,
        correlation_id: str | None = None,
        commit: bool = False,
    ) -> OutreachMessage:
        """Lock current SHA-256 approval_version_hash and transition draft to APPROVED."""
        draft = await OutreachService.get_draft(session, draft_id)
        if draft.draft_status == DraftStatus.SENT:
            raise ConflictError("Draft has already been sent.")
        if draft.draft_status == DraftStatus.CANCELLED:
            raise ConflictError("Cannot approve a rejected/cancelled draft.")

        contact = await session.get(Contact, draft.contact_id)
        if (
            contact is None
            or contact.contact_status != ContactStatus.GMAIL_READY
            or not contact.email_address
        ):
            raise PolicyViolationError(
                "Cannot approve draft without an active GMAIL_READY contact.",
                code="CONTACT_NOT_GMAIL_READY",
            )

        claim_violations = find_forbidden_draft_claims(draft.subject, draft.body_text)
        if claim_violations:
            raise ValidationFailedError(
                "Cannot approve draft containing forbidden commitments: "
                + ", ".join(claim_violations),
                code="DRAFT_FORBIDDEN_CLAIMS",
                details={"violations": claim_violations},
            )

        locked_hash = compute_approval_version_hash(
            draft.subject,
            draft.body_text,
            contact.email_normalized or contact.email_address,
        )
        before_snapshot = {
            "draft_status": draft.draft_status.value,
            "approval_status": draft.approval_status,
            "approval_version_hash": draft.approval_version_hash,
        }

        draft.approval_version_hash = locked_hash
        draft.draft_status = DraftStatus.APPROVED
        draft.approval_status = "APPROVED"
        draft.approved_by = actor_id.strip() or "operator"
        draft.approved_at = utc_now()
        draft.last_error = None

        await session.flush()
        await record_audit_event(
            session,
            actor_type="OPERATOR",
            actor_id=draft.approved_by,
            action="APPROVE_OUTREACH_DRAFT",
            entity_type="outreach_message",
            entity_id=str(draft.id),
            before_json=before_snapshot,
            after_json={
                "draft_status": draft.draft_status.value,
                "approval_status": draft.approval_status,
                "approval_version_hash": locked_hash,
            },
            reason=(reason or "").strip() or "Operator approved immutable outreach draft version.",
            correlation_id=correlation_id,
        )

        if commit:
            await session.commit()
            await session.refresh(draft)
        return draft

    @staticmethod
    async def reject_draft(
        session: AsyncSession,
        draft_id: uuid.UUID,
        *,
        actor_id: str,
        reason: str,
        correlation_id: str | None = None,
        commit: bool = False,
    ) -> OutreachMessage:
        """Reject/cancel an outreach draft with a required audit reason."""
        cleaned_reason = (reason or "").strip()
        if len(cleaned_reason) < 3:
            raise ValidationFailedError(
                "Rejecting an outreach draft requires a reason of at least 3 characters."
            )

        draft = await OutreachService.get_draft(session, draft_id)
        if draft.draft_status == DraftStatus.SENT:
            raise ConflictError("Cannot reject an outreach draft that has already been sent.")

        before_snapshot = {
            "draft_status": draft.draft_status.value,
            "approval_status": draft.approval_status,
        }
        draft.draft_status = DraftStatus.CANCELLED
        draft.approval_status = "REJECTED"
        draft.last_error = cleaned_reason
        draft.next_follow_up_at = None

        await session.flush()
        await record_audit_event(
            session,
            actor_type="OPERATOR",
            actor_id=actor_id.strip() or "operator",
            action="REJECT_OUTREACH_DRAFT",
            entity_type="outreach_message",
            entity_id=str(draft.id),
            before_json=before_snapshot,
            after_json={
                "draft_status": draft.draft_status.value,
                "approval_status": draft.approval_status,
            },
            reason=cleaned_reason,
            correlation_id=correlation_id,
        )

        if commit:
            await session.commit()
            await session.refresh(draft)
        return draft

    @staticmethod
    async def send_draft(
        session: AsyncSession,
        draft_id: uuid.UUID,
        *,
        idempotency_key: str,
        actor_id: str,
        settings: Settings | None = None,
        gmail_client: GmailClient | None = None,
        correlation_id: str | None = None,
        commit: bool = True,
    ) -> OutreachMessage:
        """Enforce all 13 fail-closed policy gates and send idempotently via GmailClient."""
        cfg = settings or get_settings()
        cleaned_key = (idempotency_key or "").strip()
        if not cleaned_key:
            raise ValidationFailedError(
                "Idempotency-Key header is required.",
                details={"header": "Idempotency-Key"},
            )

        async with _SEND_LOCK_MANAGER.lock(draft_id):
            draft_stmt = (
                select(OutreachMessage)
                .where(OutreachMessage.id == draft_id)
                .execution_options(populate_existing=True)
            )
            bind = session.get_bind()
            if bind is not None and bind.dialect.name == "postgresql":
                draft_stmt = draft_stmt.with_for_update()
            draft = (await session.execute(draft_stmt)).scalar_one_or_none()
            if draft is None:
                raise NotFoundError(f"Outreach draft {draft_id} not found.")

            if draft.draft_status == DraftStatus.SENT:
                if draft.idempotency_key == cleaned_key:
                    return draft
                raise ConflictError(
                    "Outreach draft has already been sent.",
                    details={"draft_id": str(draft.id)},
                )

            if (
                draft.draft_status == DraftStatus.CANCELLED
                or str(draft.approval_status or "").strip().upper() == "REJECTED"
            ):
                blocked_reason = (
                    f"Draft cannot be sent in non-sendable state "
                    f"(draft_status={draft.draft_status.value}, approval_status={draft.approval_status})."
                )
                await record_audit_event(
                    session,
                    actor_type="OPERATOR",
                    actor_id=actor_id,
                    action="OUTREACH_SEND_BLOCKED",
                    entity_type="outreach_message",
                    entity_id=str(draft.id),
                    after_json={
                        "draft_status": draft.draft_status.value,
                        "approval_status": draft.approval_status,
                    },
                    reason=blocked_reason,
                    correlation_id=correlation_id,
                )
                if commit:
                    await session.commit()
                raise SendBlockedError(
                    blocked_reason,
                    details={
                        "draft_status": draft.draft_status.value,
                        "approval_status": draft.approval_status,
                    },
                )

            # Idempotent replay check across existing messages
            existing_same_key = (
                await session.execute(
                    select(OutreachMessage).where(
                        OutreachMessage.idempotency_key == cleaned_key
                    )
                )
            ).scalar_one_or_none()
            if existing_same_key is not None:
                if existing_same_key.id == draft.id and existing_same_key.draft_status == DraftStatus.SENT:
                    return existing_same_key
                raise ConflictError(
                    "Duplicate Idempotency-Key already used for another outreach send.",
                    details={"idempotency_key": cleaned_key},
                )

            job = await session.get(Job, draft.job_id)
            contact = await session.get(Contact, draft.contact_id)
            source = (
                await session.get(Source, job.primary_source_id)
                if job is not None
                else None
            )

            resolved_client = gmail_client
            if resolved_client is None and cfg.gmail_mcp_allow_send:
                try:
                    resolved_client = GoogleGmailClient.from_settings(cfg)
                except PolicyViolationError as exc:
                    await record_audit_event(
                        session,
                        actor_type="OPERATOR",
                        actor_id=actor_id,
                        action="OUTREACH_SEND_BLOCKED",
                        entity_type="outreach_message",
                        entity_id=str(draft.id),
                        after_json={"error": exc.message, "code": exc.code},
                        reason=exc.message,
                        correlation_id=correlation_id,
                    )
                    if commit:
                        await session.commit()
                    raise SendBlockedError(exc.message, details={"reason": exc.code}) from exc

            try:
                evaluation = await OutreachPolicyGate.enforce(
                    session,
                    draft=draft,
                    job=job,
                    contact=contact,
                    source=source,
                    settings=cfg,
                    gmail_client=resolved_client,
                    idempotency_key=cleaned_key,
                )
            except SendBlockedError as exc:
                await record_audit_event(
                    session,
                    actor_type="OPERATOR",
                    actor_id=actor_id,
                    action="OUTREACH_SEND_BLOCKED",
                    entity_type="outreach_message",
                    entity_id=str(draft.id),
                    after_json=exc.details,
                    reason=exc.message,
                    correlation_id=correlation_id,
                )
                if commit:
                    await session.commit()
                raise

            if resolved_client is None:
                raise SendBlockedError(
                    "Gmail client is unavailable; failing closed.",
                    details={"effective_mode": evaluation.effective_mode.value},
                )

            if contact is None or not contact.email_address:
                raise SendBlockedError(
                    "Recipient contact or email address is missing; failing closed.",
                    details={"draft_id": str(draft.id)},
                )
            recipient = normalize_email(contact.email_normalized or contact.email_address)

            try:
                send_result = await resolved_client.send_message(
                    GmailSendRequest(
                        to_email=recipient,
                        subject=draft.subject,
                        body_text=draft.body_text,
                        sender_email=cfg.gmail_sender_email,
                        thread_id=draft.provider_thread_id,
                        idempotency_key=cleaned_key,
                    )
                )
            except Exception as exc:
                draft.draft_status = DraftStatus.FAILED
                draft.last_error = redact_string(
                    str(exc),
                    extra_secrets=cfg.iter_secret_values(),
                )[:1000]
                await session.flush()
                await record_audit_event(
                    session,
                    actor_type="OPERATOR",
                    actor_id=actor_id,
                    action="OUTREACH_SEND_FAILED",
                    entity_type="outreach_message",
                    entity_id=str(draft.id),
                    after_json={"error": draft.last_error, "error_type": type(exc).__name__},
                    reason="Gmail API send failed.",
                    correlation_id=correlation_id,
                )
                if commit:
                    await session.commit()
                raise

            db_map = await OutreachPolicyGate._load_system_settings_map(session)
            max_follow_ups = max(0, int(db_map.get("max_follow_ups", 1)))
            follow_up_delay_hours = max(1, int(db_map.get("follow_up_delay_hours", 72)))

            draft.draft_status = DraftStatus.SENT
            draft.sent_at = send_result.sent_at
            draft.provider_message_id = send_result.provider_message_id
            draft.provider_thread_id = send_result.provider_thread_id
            draft.idempotency_key = cleaned_key
            draft.last_error = None
            if (
                draft.reply_status == ReplyStatus.NONE
                and int(draft.follow_up_count or 0) < max_follow_ups
            ):
                draft.next_follow_up_at = send_result.sent_at + timedelta(
                    hours=follow_up_delay_hours
                )
            else:
                draft.next_follow_up_at = None

            await session.flush()
            await record_audit_event(
                session,
                actor_type="OPERATOR",
                actor_id=actor_id,
                action="OUTREACH_SENT",
                entity_type="outreach_message",
                entity_id=str(draft.id),
                after_json={
                    "provider_message_id": draft.provider_message_id,
                    "provider_thread_id": draft.provider_thread_id,
                    "effective_mode": evaluation.effective_mode.value,
                    "recipient_domain": recipient.rsplit("@", 1)[-1],
                    "policy_gates": evaluation.to_check_dicts(),
                },
                reason=f"Outreach email sent via Gmail in {evaluation.effective_mode.value} mode.",
                correlation_id=correlation_id,
            )

            if commit:
                await session.commit()
                await session.refresh(draft)
            return draft

    @staticmethod
    async def pause_outreach(
        session: AsyncSession,
        *,
        paused: bool,
        reason: str,
        actor_id: str,
        settings: Settings | None = None,
        correlation_id: str | None = None,
        commit: bool = True,
    ) -> bool:
        """Set outreach_global_pause with fail-closed Shadow Mode protection."""
        cleaned_reason = (reason or "").strip()
        if len(cleaned_reason) < 3:
            raise ValidationFailedError(
                "A reason (min 3 characters) is required to pause or resume outreach."
            )

        cfg = settings or get_settings()
        db_map = await OutreachPolicyGate._load_system_settings_map(session)
        effective_mode = OutreachPolicyGate.resolve_effective_mode(cfg, db_map)

        if paused is False and cfg.outreach_global_pause:
            raise SendBlockedError(
                "Cannot unpause global outreach while OUTREACH_GLOBAL_PAUSE=true is enforced by environment."
            )
        if paused is False and (
            not cfg.gmail_mcp_allow_send or effective_mode == OutreachMode.SHADOW
        ):
            raise SendBlockedError(
                "Cannot unpause global outreach while Shadow Mode or GMAIL_MCP_ALLOW_SEND=false is active."
            )

        row = (
            await session.execute(
                select(SystemSetting).where(
                    SystemSetting.key == "outreach_global_pause"
                )
            )
        ).scalar_one_or_none()
        before_val = bool(_extract_val(row.value_json)) if row is not None else cfg.outreach_global_pause

        if row is not None:
            row.value_json = {"value": paused}
            row.version = int(row.version or 1) + 1
            row.updated_by = actor_id
        else:
            row = SystemSetting(
                key="outreach_global_pause",
                value_json={"value": paused},
                version=1,
                description="Master kill switch pausing all outreach send operations.",
                updated_by=actor_id,
            )
            session.add(row)

        await session.flush()
        await record_audit_event(
            session,
            actor_type="OPERATOR",
            actor_id=actor_id.strip() or "operator",
            action="PAUSE_OUTREACH" if paused else "RESUME_OUTREACH",
            entity_type="system_settings",
            entity_id="outreach_global_pause",
            before_json={"outreach_global_pause": before_val},
            after_json={"outreach_global_pause": paused},
            reason=cleaned_reason,
            correlation_id=correlation_id,
        )

        if commit:
            await session.commit()
        return paused

    @staticmethod
    async def list_events(
        session: AsyncSession,
        *,
        draft_id: uuid.UUID | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> tuple[list[dict[str, Any]], int]:
        stmt = select(AuditEvent)
        count_stmt = select(func.count()).select_from(AuditEvent)

        if draft_id is not None:
            cond = (
                (AuditEvent.entity_type == "outreach_message")
                & (AuditEvent.entity_id == str(draft_id))
            )
        else:
            cond = or_(
                AuditEvent.entity_type == "outreach_message",
                AuditEvent.action.in_(["PAUSE_OUTREACH", "RESUME_OUTREACH"]),
            )

        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)

        total = int((await session.execute(count_stmt)).scalar_one() or 0)
        offset = max(0, (page - 1) * page_size)
        events = list(
            (
                await session.execute(
                    stmt.order_by(AuditEvent.created_at.desc())
                    .offset(offset)
                    .limit(page_size)
                )
            )
            .scalars()
            .all()
        )

        # Resolve job_ids and provider IDs for outreach_message events
        msg_ids: list[uuid.UUID] = []
        for ev in events:
            if ev.entity_type == "outreach_message":
                try:
                    msg_ids.append(uuid.UUID(ev.entity_id))
                except (ValueError, TypeError):
                    pass

        msg_map: dict[str, OutreachMessage] = {}
        if msg_ids:
            msg_rows = (
                await session.execute(
                    select(OutreachMessage).where(OutreachMessage.id.in_(msg_ids))
                )
            ).scalars().all()
            msg_map = {str(m.id): m for m in msg_rows}

        serialized: list[dict[str, Any]] = []
        for ev in events:
            msg = msg_map.get(ev.entity_id) if ev.entity_type == "outreach_message" else None
            after_data = ev.after_json if isinstance(ev.after_json, dict) else {}
            serialized.append(
                {
                    "id": str(ev.id),
                    "draft_id": ev.entity_id if ev.entity_type == "outreach_message" else None,
                    "job_id": (
                        str(msg.job_id)
                        if msg is not None
                        else after_data.get("job_id")
                    ),
                    "event_type": ev.action,
                    "actor_id": ev.actor_id,
                    "detail": ev.reason,
                    "provider_message_id": (
                        msg.provider_message_id
                        if msg is not None
                        else after_data.get("provider_message_id")
                    ),
                    "provider_thread_id": (
                        msg.provider_thread_id
                        if msg is not None
                        else after_data.get("provider_thread_id")
                    ),
                    "created_at": ev.created_at.isoformat(),
                }
            )

        return serialized, total
