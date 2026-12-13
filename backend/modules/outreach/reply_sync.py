"""Gmail thread synchronization, reply classification, opt-out suppression, and follow-up cancellation."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings, get_settings
from backend.core.logging import get_logger
from backend.db.models.enums import DraftStatus, ReplyStatus
from backend.db.models.outreach import Contact, OutreachMessage
from backend.integrations.gmail.client import GmailClient, GmailThreadMessage
from backend.modules.audit.service import record_audit_event
from backend.modules.contacts.suppression import SuppressionService, normalize_email

logger = get_logger(__name__)

_OPT_OUT_RE = re.compile(
    r"(?i)\b(?:unsubscribe|opt[\s-]?out|stop\s+emailing|do\s+not\s+contact|"
    r"remove\s+me|take\s+me\s+off|ngừng\s+gửi|hủy\s+đăng\s+ký)\b"
)
_NEGATIVE_RE = re.compile(
    r"(?i)\b(?:not\s+interested|no\s+thanks|no\s+thank\s+you|position\s+(?:is\s+)?filled|"
    r"already\s+hired|no\s+longer\s+looking|không\s+có\s+nhu\s+cầu)\b"
)
_POSITIVE_RE = re.compile(
    r"(?i)\b(?:interested|let'?s\s+talk|schedule\s+a\s+call|happy\s+to\s+chat|"
    r"send\s+(?:a\s+)?proposal|sounds\s+good|available\s+for|trao\s+đổi\s+thêm)\b"
)


def classify_reply_text(text: str) -> ReplyStatus:
    """Deterministically classify a reply body/snippet into ReplyStatus."""
    content = (text or "").strip()
    if not content:
        return ReplyStatus.REPLIED
    if _OPT_OUT_RE.search(content):
        return ReplyStatus.OPT_OUT
    if _NEGATIVE_RE.search(content):
        return ReplyStatus.NEGATIVE
    if _POSITIVE_RE.search(content):
        return ReplyStatus.POSITIVE
    return ReplyStatus.REPLIED


@dataclass(slots=True)
class ReplySyncSummary:
    """Summary of a Gmail thread synchronization pass."""

    threads_checked: int = 0
    replies_detected: int = 0
    opt_outs_suppressed: int = 0
    follow_ups_cancelled: int = 0
    errors: list[str] = field(default_factory=list)


class ReplySyncService:
    """Polls Gmail threads for sent outreach, classifies replies, and enforces opt-out."""

    @staticmethod
    def _filter_inbound_replies(
        messages: list[GmailThreadMessage],
        *,
        sent_message_id: str | None,
        sender_email: str,
    ) -> list[GmailThreadMessage]:
        normalized_sender = normalize_email(sender_email)
        inbound: list[GmailThreadMessage] = []
        for msg in messages:
            if sent_message_id and msg.message_id == sent_message_id:
                continue
            if normalized_sender and normalize_email(msg.sender_email) == normalized_sender:
                continue
            inbound.append(msg)
        return inbound

    @staticmethod
    async def sync_thread_for_message(
        session: AsyncSession,
        draft: OutreachMessage,
        gmail_client: GmailClient,
        *,
        settings: Settings | None = None,
        correlation_id: str | None = None,
    ) -> ReplyStatus | None:
        """Check one sent OutreachMessage's thread for inbound replies."""
        if not draft.provider_thread_id:
            return None

        cfg = settings or get_settings()
        thread_messages = await gmail_client.list_thread_messages(draft.provider_thread_id)
        inbound = ReplySyncService._filter_inbound_replies(
            thread_messages,
            sent_message_id=draft.provider_message_id,
            sender_email=cfg.gmail_sender_email,
        )
        if not inbound:
            return None

        # Classify latest inbound message (prioritize OPT_OUT if any message opts out)
        classified = ReplyStatus.REPLIED
        for msg in inbound:
            candidate = classify_reply_text(f"{msg.subject}\n{msg.body_text}\n{msg.snippet}")
            if candidate == ReplyStatus.OPT_OUT:
                classified = ReplyStatus.OPT_OUT
                break
            if candidate == ReplyStatus.NEGATIVE and classified != ReplyStatus.OPT_OUT:
                classified = ReplyStatus.NEGATIVE
            elif candidate == ReplyStatus.POSITIVE and classified == ReplyStatus.REPLIED:
                classified = ReplyStatus.POSITIVE

        previous_reply_status = draft.reply_status.value
        had_follow_up = draft.next_follow_up_at is not None

        draft.reply_status = classified
        # Cancel scheduled follow-ups immediately on ANY reply or opt-out
        draft.next_follow_up_at = None

        contact = await session.get(Contact, draft.contact_id)
        recipient_email = (
            normalize_email(contact.email_normalized or contact.email_address or "")
            if contact is not None
            else ""
        )

        if classified == ReplyStatus.OPT_OUT:
            suppress_target = recipient_email or normalize_email(inbound[-1].sender_email)
            if suppress_target:
                await SuppressionService.ensure_suppressed(
                    session,
                    email=suppress_target,
                    reason="Recipient opted out via Gmail reply.",
                    source="reply_sync",
                    actor_type="SYSTEM",
                    actor_id="reply_sync",
                    correlation_id=correlation_id,
                )

            # Cancel follow-ups on all other drafts addressed to the same contact
            if contact is not None:
                sibling_drafts = list(
                    (
                        await session.execute(
                            select(OutreachMessage).where(
                                OutreachMessage.contact_id == contact.id,
                                OutreachMessage.next_follow_up_at.is_not(None),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                for sib in sibling_drafts:
                    sib.next_follow_up_at = None

        await session.flush()
        if previous_reply_status != classified.value or had_follow_up:
            await record_audit_event(
                session,
                actor_type="SYSTEM",
                actor_id="reply_sync",
                action="OUTREACH_REPLY_SYNCED",
                entity_type="outreach_message",
                entity_id=str(draft.id),
                before_json={
                    "reply_status": previous_reply_status,
                    "had_scheduled_follow_up": had_follow_up,
                },
                after_json={
                    "reply_status": classified.value,
                    "next_follow_up_at": None,
                    "provider_thread_id": draft.provider_thread_id,
                    "inbound_message_count": len(inbound),
                },
                reason=f"Gmail thread reply detected ({classified.value}); follow-ups cancelled.",
                correlation_id=correlation_id,
            )
        return classified

    @staticmethod
    async def sync_all_sent_threads(
        session: AsyncSession,
        gmail_client: GmailClient,
        *,
        settings: Settings | None = None,
        correlation_id: str | None = None,
        commit: bool = False,
    ) -> ReplySyncSummary:
        """Synchronize all sent outreach threads and cancel follow-ups on any reply."""
        summary = ReplySyncSummary()
        sent_rows = list(
            (
                await session.execute(
                    select(OutreachMessage).where(
                        OutreachMessage.draft_status == DraftStatus.SENT,
                        OutreachMessage.provider_thread_id.is_not(None),
                    )
                )
            )
            .scalars()
            .all()
        )

        for draft in sent_rows:
            summary.threads_checked += 1
            previous_reply_status = draft.reply_status.value
            had_follow_up = draft.next_follow_up_at is not None
            try:
                status = await ReplySyncService.sync_thread_for_message(
                    session,
                    draft,
                    gmail_client,
                    settings=settings,
                    correlation_id=correlation_id,
                )
                if status is not None:
                    changed = previous_reply_status != status.value or had_follow_up
                    if changed:
                        summary.replies_detected += 1
                        if status == ReplyStatus.OPT_OUT:
                            summary.opt_outs_suppressed += 1
                    if had_follow_up and draft.next_follow_up_at is None:
                        summary.follow_ups_cancelled += 1
            except Exception as exc:
                err_msg = f"Thread {draft.provider_thread_id} sync error: {type(exc).__name__}"
                logger.warning("Reply sync failed for thread", extra={"entity_id": str(draft.id)})
                summary.errors.append(err_msg)

        if commit:
            await session.commit()
        return summary
