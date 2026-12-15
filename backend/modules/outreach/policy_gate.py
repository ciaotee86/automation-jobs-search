"""13-point fail-closed OutreachPolicyGate enforcing Shadow Mode and send safety."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings, get_settings
from backend.core.errors import SendBlockedError
from backend.core.logging import get_logger
from backend.db.base import utc_now
from backend.db.models.enums import (
    ContactStatus,
    DeliveryMode,
    DraftStatus,
    DurationBucket,
    EligibilityStatus,
    EngagementModel,
    HiringStatus,
    JobLifecycleStatus,
    OutreachMode,
    PolicyStatus,
)
from backend.db.models.job import Job, JobAnalysis
from backend.db.models.operations import SystemSetting
from backend.db.models.outreach import Contact, OutreachMessage
from backend.db.models.source import Source
from backend.integrations.gmail.client import GmailClient
from backend.modules.analysis.deep_analyzer import find_unapproved_commitment_violations
from backend.modules.contacts.suppression import (
    SuppressionService,
    extract_email_domain,
    normalize_email,
)
from backend.modules.eligibility.rules import (
    APPROVED_MARKET_COUNTRY_CODES,
    EXCLUDED_COUNTRY_CODES,
    detect_hard_reject_rules,
)
from backend.modules.outreach.drafter import find_forbidden_draft_claims
from backend.modules.sources.policy import (
    is_platform_messaging_only_source,
    is_upwork_source,
)

logger = get_logger(__name__)

_CLOSED_HIRING_STATUSES = frozenset(
    {
        HiringStatus.CLOSED,
        HiringStatus.FILLED,
        HiringStatus.AWARDED,
        HiringStatus.DELISTED,
    }
)


def compute_approval_version_hash(
    subject: str,
    body_text: str,
    recipient_email: str | None = None,
) -> str:
    """Compute immutable SHA-256 approval hash bound to recipient, subject, and body."""
    canonical = json.dumps(
        {
            "recipient": normalize_email(recipient_email or ""),
            "subject": (subject or "").strip(),
            "body_text": (body_text or "").strip(),
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(slots=True)
class GateCheckResult:
    """Single named gate check outcome exposed in API responses and audit logs."""

    gate_key: str
    label: str
    passed: bool
    detail: str | None = None


@dataclass(slots=True)
class PolicyGateEvaluation:
    """Aggregated 13-point policy gate evaluation result."""

    allowed: bool
    effective_mode: OutreachMode
    checks: list[GateCheckResult] = field(default_factory=list)
    blocking_reasons: list[str] = field(default_factory=list)

    def to_check_dicts(self) -> list[dict[str, Any]]:
        return [
            {
                "gate_key": c.gate_key,
                "label": c.label,
                "passed": c.passed,
                "detail": c.detail,
            }
            for c in self.checks
        ]


def _extract_setting_val(raw: Any) -> Any:
    if isinstance(raw, dict) and "value" in raw and len(raw) == 1:
        return raw["value"]
    return raw


def _utc_day_start(now: datetime) -> datetime:
    ref = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    return ref.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


class OutreachPolicyGate:
    """Fail-closed 13-point gate that blocks all sends unless every condition holds."""

    @staticmethod
    async def _load_system_settings_map(session: AsyncSession) -> dict[str, Any]:
        rows = list((await session.execute(select(SystemSetting))).scalars().all())
        return {row.key: _extract_setting_val(row.value_json) for row in rows}

    @staticmethod
    def resolve_effective_mode(
        settings: Settings,
        db_map: dict[str, Any],
    ) -> OutreachMode:
        """Resolve effective OutreachMode fail-closed (SHADOW if allow_send=False)."""
        if not settings.gmail_mcp_allow_send:
            return OutreachMode.SHADOW

        raw = str(db_map.get("outreach_mode", settings.outreach_mode) or "shadow").strip().lower()
        if raw == "approval":
            return OutreachMode.APPROVAL
        if raw in {"auto", "controlled_auto"}:
            return OutreachMode.CONTROLLED_AUTO
        return OutreachMode.SHADOW

    @staticmethod
    async def evaluate(
        session: AsyncSession,
        *,
        draft: OutreachMessage,
        job: Job | None = None,
        contact: Contact | None = None,
        source: Source | None = None,
        settings: Settings | None = None,
        gmail_client: GmailClient | None = None,
        idempotency_key: str | None = None,
        require_idempotency_key: bool = False,
        now: datetime | None = None,
        db_map: dict[str, Any] | None = None,
    ) -> PolicyGateEvaluation:
        """Evaluate all 13 fail-closed send gates; never raises on missing config."""
        cfg = settings or get_settings()
        check_time = now or utc_now()
        if check_time.tzinfo is None:
            check_time = check_time.replace(tzinfo=timezone.utc)

        checks: list[GateCheckResult] = []
        blocking_reasons: list[str] = []

        def _add(gate_key: str, label: str, passed: bool, detail: str | None = None) -> None:
            checks.append(GateCheckResult(gate_key=gate_key, label=label, passed=passed, detail=detail))
            if not passed:
                blocking_reasons.append(detail or f"{label} failed")

        try:
            resolved_db_map = (
                db_map
                if db_map is not None
                else await OutreachPolicyGate._load_system_settings_map(session)
            )
        except Exception as exc:
            _add(
                "config_load",
                "Runtime settings verification",
                False,
                f"Failed to load system_settings fail-closed: {type(exc).__name__}",
            )
            return PolicyGateEvaluation(
                allowed=False,
                effective_mode=OutreachMode.SHADOW,
                checks=checks,
                blocking_reasons=blocking_reasons,
            )

        resolved_job = job or await session.get(Job, draft.job_id)
        resolved_contact = contact or await session.get(Contact, draft.contact_id)
        resolved_source = source or (
            await session.get(Source, resolved_job.primary_source_id)
            if resolved_job is not None
            else None
        )

        # 1. Mode != SHADOW (+ non-sendable draft status & immutable approval verification)
        effective_mode = OutreachPolicyGate.resolve_effective_mode(cfg, resolved_db_map)
        mode_ok = effective_mode != OutreachMode.SHADOW
        mode_detail = f"Effective mode is {effective_mode.value}."
        if effective_mode == OutreachMode.SHADOW:
            mode_detail = "Sending is disabled in Shadow Mode."
        elif draft.draft_status in {DraftStatus.SENT, DraftStatus.CANCELLED} or (
            str(draft.approval_status or "").strip().upper() == "REJECTED"
        ):
            mode_ok = False
            mode_detail = (
                f"Draft cannot be sent in non-sendable state "
                f"(draft_status={draft.draft_status.value}, approval_status={draft.approval_status})."
            )
        elif effective_mode == OutreachMode.APPROVAL:
            expected_hash = compute_approval_version_hash(
                draft.subject,
                draft.body_text,
                resolved_contact.email_normalized or resolved_contact.email_address
                if resolved_contact is not None
                else None,
            )
            if (
                draft.draft_status != DraftStatus.APPROVED
                or draft.approval_status != "APPROVED"
                or not draft.approval_version_hash
                or draft.approval_version_hash != expected_hash
            ):
                mode_ok = False
                mode_detail = (
                    "Approval Mode requires draft_status=APPROVED with matching "
                    "immutable approval_version_hash."
                )
        _add("mode_not_shadow", "Sending mode active (non-Shadow)", mode_ok, mode_detail)

        # 2. GMAIL_MCP_ALLOW_SEND == True
        allow_send_ok = cfg.gmail_mcp_allow_send is True
        _add(
            "gmail_allow_send",
            "GMAIL_MCP_ALLOW_SEND enabled",
            allow_send_ok,
            None if allow_send_ok else "GMAIL_MCP_ALLOW_SEND is false.",
        )

        # 3. outreach_global_pause == False (fail closed when DB row is absent)
        db_pause = resolved_db_map.get("outreach_global_pause")
        global_paused = bool(cfg.outreach_global_pause) or (
            bool(db_pause) if db_pause is not None else True
        )
        _add(
            "outreach_global_pause",
            "Global outreach pause inactive",
            not global_paused,
            "Global outreach pause is active." if global_paused else None,
        )

        # 4. Source policy_status == APPROVED (and not Upwork)
        source_ok = (
            resolved_source is not None
            and resolved_source.policy_status == PolicyStatus.APPROVED
            and not is_upwork_source(name=resolved_source.name, base_url=resolved_source.base_url)
        )
        _add(
            "source_approved",
            "Source policy APPROVED",
            source_ok,
            None
            if source_ok
            else f"Source is missing or policy_status={resolved_source.policy_status.value if resolved_source else 'MISSING'}.",
        )

        # 5. Contact status == GMAIL_READY (and source not platform_messaging_only)
        platform_only_source = bool(
            resolved_source is not None
            and is_platform_messaging_only_source(
                name=resolved_source.name,
                base_url=resolved_source.base_url,
                config_json=resolved_source.config_json,
            )
        )
        contact_ready = (
            resolved_contact is not None
            and resolved_contact.contact_status == ContactStatus.GMAIL_READY
            and not platform_only_source
        )
        _add(
            "contact_gmail_ready",
            "Contact status GMAIL_READY",
            contact_ready,
            None
            if contact_ready
            else (
                "Source enforces platform_messaging_only policy."
                if platform_only_source
                else f"Contact status is {resolved_contact.contact_status.value if resolved_contact else 'MISSING'}."
            ),
        )

        # 6. Evidence-backed recipient contact
        recipient_email = (
            normalize_email(
                resolved_contact.email_normalized or resolved_contact.email_address or ""
            )
            if resolved_contact is not None
            else ""
        )
        evidence_ok = bool(
            resolved_contact is not None
            and recipient_email
            and (
                (resolved_contact.evidence_text and resolved_contact.evidence_text.strip())
                or (resolved_contact.evidence_url and resolved_contact.evidence_url.strip())
            )
            and resolved_contact.verification_method != "anti_guessing_rejected"
        )
        _add(
            "evidence_backed_contact",
            "Evidence-backed recipient email",
            evidence_ok,
            None if evidence_ok else "Recipient email lacks stored evidence provenance.",
        )

        # 7. Not suppressed
        suppressed = False
        supp_detail: str | None = None
        if recipient_email:
            suppressed, supp_entry = await SuppressionService.is_suppressed(
                session, email=recipient_email
            )
            if suppressed and supp_entry is not None:
                supp_detail = f"Recipient matches active suppression entry ({supp_entry.reason})."
        else:
            suppressed = True
            supp_detail = "No recipient email to evaluate against suppression list."
        _add("not_suppressed", "No active suppression or opt-out", not suppressed, supp_detail)

        # 8. Allowed geography
        geo_ok = False
        geo_detail: str | None = None
        if resolved_job is None:
            geo_detail = "Associated job record is missing."
        else:
            cc = (resolved_job.country_code or "").strip().upper() or None
            if cc and cc in EXCLUDED_COUNTRY_CODES:
                geo_detail = f"Geography '{cc}' is excluded by policy."
            elif cc and cc not in APPROVED_MARKET_COUNTRY_CODES:
                geo_detail = f"Geography '{cc}' is outside approved target markets."
            elif cc is None and effective_mode == OutreachMode.CONTROLLED_AUTO:
                geo_detail = "Controlled Auto requires explicit approved geography."
            else:
                geo_ok = True
        _add("allowed_geography", "Allowed target geography", geo_ok, geo_detail)

        # 9. Low-risk job classification & open availability
        low_risk_ok = False
        risk_detail: str | None = None
        if resolved_job is None:
            risk_detail = "Associated job record is missing."
        elif resolved_job.lifecycle_status == JobLifecycleStatus.REJECTED:
            risk_detail = "Job lifecycle status is REJECTED."
        elif resolved_job.engagement_model == EngagementModel.EMPLOYEE:
            risk_detail = "Job engagement_model is EMPLOYEE."
        elif resolved_job.eligibility_status == EligibilityStatus.REJECT:
            risk_detail = "Job eligibility_status is REJECT."
        elif resolved_job.delivery_mode in {DeliveryMode.ONSITE, DeliveryMode.HYBRID}:
            risk_detail = f"Job delivery_mode is {resolved_job.delivery_mode.value}."
        elif resolved_job.duration_bucket == DurationBucket.OVER_8_WEEKS:
            risk_detail = "Job duration_bucket is OVER_8_WEEKS."
        elif resolved_job.hiring_status in _CLOSED_HIRING_STATUSES:
            risk_detail = f"Job hiring status is {resolved_job.hiring_status.value}."
        else:
            hard_rules = detect_hard_reject_rules(
                title=resolved_job.title,
                description=resolved_job.description,
                country_code=resolved_job.country_code,
                location_text=resolved_job.location_text,
                remote_status=resolved_job.remote_status,
                engagement_type=resolved_job.engagement_type,
                duration_min_days=resolved_job.duration_min_days,
                duration_max_days=resolved_job.duration_max_days,
                duration_bucket=resolved_job.duration_bucket,
                engagement_model=resolved_job.engagement_model,
                delivery_mode=resolved_job.delivery_mode,
            )
            if hard_rules:
                risk_detail = "Hard eligibility reject rule triggered: " + ", ".join(
                    r.rule_code for r in hard_rules
                )
            else:
                latest_analysis = (
                    await session.execute(
                        select(JobAnalysis)
                        .where(JobAnalysis.job_id == resolved_job.id)
                        .order_by(JobAnalysis.created_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                high_risks: list[str] = []
                if latest_analysis and isinstance(latest_analysis.result_json, dict):
                    for r in latest_analysis.result_json.get("risks") or []:
                        if isinstance(r, dict) and str(r.get("severity") or "").lower() in {
                            "high",
                            "critical",
                        }:
                            high_risks.append(str(r.get("type") or "high_risk"))
                if high_risks:
                    risk_detail = "High/critical risk classification present: " + ", ".join(high_risks)
                else:
                    low_risk_ok = True
        _add("low_risk_check", "Low-risk job classification", low_risk_ok, risk_detail)

        # 10. No unapproved price, milestone, or timeline commitment flags
        claim_violations = find_forbidden_draft_claims(draft.subject, draft.body_text)
        outline_violations = find_unapproved_commitment_violations(draft.body_text)
        all_commitments = list(dict.fromkeys([*claim_violations, *outline_violations]))
        _add(
            "no_commitment_flags",
            "No unapproved price/milestone commitments",
            len(all_commitments) == 0,
            (
                "Forbidden commitments detected: " + ", ".join(all_commitments)
                if all_commitments
                else None
            ),
        )

        # 11. Approved sender identity & Gmail authorization health
        sender_email = (cfg.gmail_sender_email or "").strip()
        sender_ok = bool(
            sender_email
            and "@" in sender_email
            and not sender_email.lower().startswith("replace_with_")
        )
        sender_detail: str | None = (
            None if sender_ok else "GMAIL_SENDER_EMAIL is not configured."
        )
        if sender_ok and gmail_client is not None:
            try:
                healthy = await gmail_client.health_check()
                if not healthy:
                    sender_ok = False
                    sender_detail = "Gmail OAuth2 authorization health check failed."
            except Exception as exc:
                sender_ok = False
                sender_detail = f"Gmail OAuth2 health check error: {type(exc).__name__}"
        _add(
            "approved_sender_identity",
            "Approved sender identity & Gmail auth healthy",
            sender_ok,
            sender_detail,
        )

        # 12. Daily, per-domain, and per-contact cooldown caps not exceeded
        day_start = _utc_day_start(check_time)
        daily_cap = max(0, int(resolved_db_map.get("daily_send_cap", 5)))
        domain_cap = max(0, int(resolved_db_map.get("per_domain_daily_cap", 2)))
        cooldown_hours = max(1, int(resolved_db_map.get("per_contact_cooldown_hours", 72)))

        sent_today_count = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(OutreachMessage)
                    .where(
                        OutreachMessage.draft_status == DraftStatus.SENT,
                        OutreachMessage.sent_at >= day_start,
                    )
                )
            ).scalar_one()
            or 0
        )

        recipient_domain = extract_email_domain(recipient_email) if recipient_email else ""
        domain_sent_today = 0
        if recipient_domain:
            domain_rows = (
                await session.execute(
                    select(Contact.email_normalized)
                    .join(OutreachMessage, OutreachMessage.contact_id == Contact.id)
                    .where(
                        OutreachMessage.draft_status == DraftStatus.SENT,
                        OutreachMessage.sent_at >= day_start,
                    )
                )
            ).scalars().all()
            domain_sent_today = sum(
                1
                for em in domain_rows
                if em and extract_email_domain(str(em)) == recipient_domain
            )

        cooldown_cutoff = check_time - timedelta(hours=cooldown_hours)
        recent_contact_sent = 0
        if recipient_email:
            recent_contact_sent = int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(OutreachMessage)
                        .join(Contact, OutreachMessage.contact_id == Contact.id)
                        .where(
                            OutreachMessage.draft_status == DraftStatus.SENT,
                            OutreachMessage.sent_at >= cooldown_cutoff,
                            Contact.email_normalized == recipient_email,
                        )
                    )
                ).scalar_one()
                or 0
            )

        caps_ok = True
        caps_detail: str | None = None
        if sent_today_count >= daily_cap:
            caps_ok = False
            caps_detail = f"Daily send cap reached ({sent_today_count}/{daily_cap})."
        elif recipient_domain and domain_sent_today >= domain_cap:
            caps_ok = False
            caps_detail = (
                f"Per-domain daily cap reached for {recipient_domain} "
                f"({domain_sent_today}/{domain_cap})."
            )
        elif recent_contact_sent > 0:
            caps_ok = False
            caps_detail = (
                f"Per-contact cooldown active ({cooldown_hours}h) for {recipient_email}."
            )
        _add("send_caps_not_exceeded", "Daily/domain/contact caps within limits", caps_ok, caps_detail)

        # 13. Idempotency key unused
        cleaned_key = (idempotency_key or "").strip()
        if require_idempotency_key and not cleaned_key:
            idemp_ok = False
            idemp_detail: str | None = "Idempotency-Key is required for outreach send."
        elif cleaned_key:
            existing_key_row = (
                await session.execute(
                    select(OutreachMessage).where(
                        OutreachMessage.idempotency_key == cleaned_key
                    )
                )
            ).scalar_one_or_none()
            if existing_key_row is not None:
                idemp_ok = False
                idemp_detail = f"Idempotency key '{cleaned_key}' has already been used."
            else:
                idemp_ok = True
                idemp_detail = None
        else:
            # Preview evaluation (GET) when no send attempt is in flight
            idemp_ok = draft.idempotency_key is None
            idemp_detail = (
                "Draft already has a consumed idempotency_key."
                if not idemp_ok
                else None
            )
        _add("idempotency_key_unused", "Idempotency key unused", idemp_ok, idemp_detail)

        allowed = all(c.passed for c in checks)
        return PolicyGateEvaluation(
            allowed=allowed,
            effective_mode=effective_mode,
            checks=checks,
            blocking_reasons=blocking_reasons,
        )

    @staticmethod
    async def enforce(
        session: AsyncSession,
        *,
        draft: OutreachMessage,
        job: Job | None = None,
        contact: Contact | None = None,
        source: Source | None = None,
        settings: Settings | None = None,
        gmail_client: GmailClient | None = None,
        idempotency_key: str | None = None,
        now: datetime | None = None,
    ) -> PolicyGateEvaluation:
        """Evaluate all 13 gates and raise 403 SendBlockedError if any fail."""
        evaluation = await OutreachPolicyGate.evaluate(
            session,
            draft=draft,
            job=job,
            contact=contact,
            source=source,
            settings=settings,
            gmail_client=gmail_client,
            idempotency_key=idempotency_key,
            require_idempotency_key=True,
            now=now,
        )
        if not evaluation.allowed:
            primary_msg = (
                "Sending is disabled in Shadow Mode."
                if evaluation.effective_mode == OutreachMode.SHADOW
                else (
                    evaluation.blocking_reasons[0]
                    if evaluation.blocking_reasons
                    else "Outreach send blocked by policy gate."
                )
            )
            raise SendBlockedError(
                primary_msg,
                details={
                    "effective_mode": evaluation.effective_mode.value,
                    "blocking_reasons": evaluation.blocking_reasons,
                    "policy_gates": evaluation.to_check_dicts(),
                },
            )
        return evaluation
