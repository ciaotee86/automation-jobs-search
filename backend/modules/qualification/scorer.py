"""Deterministic 100-point job qualification scoring rubric."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from backend.db.models.capability import Capability
from backend.db.models.enums import (
    BudgetStatus,
    CapabilityLevel,
    ContactStatus,
    DemandType,
    Disposition,
    EngagementType,
    HiringStatus,
    RemoteStatus,
)
from backend.db.models.job import Job, JobAnalysis, JobEvidence
from backend.db.models.outreach import Contact
from backend.modules.eligibility.rules import detect_hard_reject_rules

SCORE_VERSION = "score-rubric.v1"
RULE_VERSION = "eligibility-rules.v1"

BUDGET_UNKNOWN_NEUTRAL_SCORE = Decimal("7.50")

_CLOSED_HIRING_STATUSES = frozenset(
    {
        HiringStatus.CLOSED,
        HiringStatus.FILLED,
        HiringStatus.AWARDED,
        HiringStatus.DELISTED,
    }
)
_QUALIFYING_ENGAGEMENT_TYPES = frozenset(
    {
        EngagementType.FREELANCE,
        EngagementType.CONTRACT,
        EngagementType.PROJECT,
        EngagementType.PART_TIME,
    }
)


def _q2(value: Decimal | float | int) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _clamp(value: Decimal, low: Decimal, high: Decimal) -> Decimal:
    return max(low, min(high, value))


@dataclass(slots=True)
class ScoringBreakdownResult:
    """Deterministic scoring output before/after DB persistence."""

    score_version: str
    rule_version: str
    total_score: Decimal
    skill_fit_score: Decimal
    scope_score: Decimal
    demand_score: Decimal
    budget_score: Decimal
    contact_score: Decimal
    delivery_fit_score: Decimal
    disposition: Disposition
    hard_rejection_rules: list[str] = field(default_factory=list)
    reason_json: dict[str, Any] = field(default_factory=dict)


def _score_skill_fit(
    job: Job,
    analysis_json: dict[str, Any],
    capabilities: Sequence[Capability],
) -> tuple[Decimal, dict[str, Any]]:
    cap_by_id = {str(cap.id): cap for cap in capabilities if getattr(cap, "active", True)}
    matches = analysis_json.get("capability_matches")
    if isinstance(matches, list) and matches:
        points = Decimal("0.00")
        matched_details: list[dict[str, str]] = []
        l4_triggered = False

        for item in matches:
            if not isinstance(item, dict):
                continue
            cap_id = str(item.get("capability_id") or "")
            fit = str(item.get("fit") or "unknown").strip().lower()
            cap = cap_by_id.get(cap_id)
            level = (
                cap.level
                if cap is not None and isinstance(cap.level, CapabilityLevel)
                else None
            )
            if level is None and cap is not None:
                try:
                    level = CapabilityLevel(str(cap.level))
                except ValueError:
                    level = None

            if level == CapabilityLevel.L4_OUT_OF_SCOPE:
                if fit in {"strong", "partial"}:
                    l4_triggered = True
                    points -= Decimal("12.00")
            elif level == CapabilityLevel.L1_PROVEN:
                if fit == "strong":
                    points += Decimal("15.00")
                elif fit == "partial":
                    points += Decimal("10.00")
                elif fit == "weak":
                    points += Decimal("5.00")
            elif level == CapabilityLevel.L2_AI_ASSISTED:
                if fit == "strong":
                    points += Decimal("13.00")
                elif fit == "partial":
                    points += Decimal("9.00")
                elif fit == "weak":
                    points += Decimal("4.00")
            elif level == CapabilityLevel.L3_EXPERIMENTAL:
                if fit == "strong":
                    points += Decimal("8.00")
                elif fit == "partial":
                    points += Decimal("5.00")
                elif fit == "weak":
                    points += Decimal("2.00")
            else:
                if fit == "strong":
                    points += Decimal("10.00")
                elif fit == "partial":
                    points += Decimal("6.00")

            matched_details.append(
                {
                    "capability_id": cap_id,
                    "fit": fit,
                    "level": level.value if level else "UNKNOWN",
                }
            )

        if l4_triggered and points < Decimal("0.00"):
            points = Decimal("0.00")
        score = _clamp(_q2(points), Decimal("0.00"), Decimal("30.00"))
        return score, {"mode": "capability_matches", "matches": matched_details, "l4_triggered": l4_triggered}

    # Deterministic keyword fallback when no AI capability_matches exist yet.
    text_blob = f"{job.title} {job.description}".lower()
    active_caps = [cap for cap in capabilities if getattr(cap, "active", True)]
    if not active_caps:
        return Decimal("15.00"), {"mode": "no_capability_catalog_baseline"}

    best = Decimal("0.00")
    matched_groups: list[str] = []
    for cap in active_caps:
        tokens = [
            tok.strip(" ,.;:/()").lower()
            for tok in f"{cap.service_group} {cap.capability_name}".split()
            if len(tok.strip(" ,.;:/()")) >= 4
        ]
        hits = sum(1 for tok in set(tokens) if tok in text_blob)
        if hits == 0:
            continue
        matched_groups.append(cap.capability_name)
        if cap.level == CapabilityLevel.L1_PROVEN:
            best = max(best, Decimal(min(28, 14 + hits * 3)))
        elif cap.level == CapabilityLevel.L2_AI_ASSISTED:
            best = max(best, Decimal(min(24, 12 + hits * 3)))
        elif cap.level == CapabilityLevel.L3_EXPERIMENTAL:
            best = max(best, Decimal(min(15, 8 + hits * 2)))

    score = _clamp(_q2(best), Decimal("0.00"), Decimal("30.00"))
    return score, {"mode": "keyword_overlap", "matched_capabilities": matched_groups}


def _score_scope_clarity(
    job: Job,
    analysis_json: dict[str, Any],
    evidences: Sequence[JobEvidence],
) -> tuple[Decimal, dict[str, Any]]:
    deliverables = analysis_json.get("deliverables")
    deliverable_count = len(deliverables) if isinstance(deliverables, list) else 0
    if deliverable_count >= 3:
        deliv_pts = Decimal("8.00")
    elif deliverable_count >= 1:
        deliv_pts = Decimal("5.00")
    else:
        deliv_pts = Decimal("2.00") if len(job.description or "") >= 120 else Decimal("1.00")

    duration_obj = analysis_json.get("duration") if isinstance(analysis_json.get("duration"), dict) else {}
    has_duration = (
        job.duration_min_days is not None
        or job.duration_max_days is not None
        or duration_obj.get("min_days") is not None
        or duration_obj.get("max_days") is not None
    )
    dur_pts = Decimal("5.00") if has_duration else Decimal("2.00")

    desc_pts = Decimal("3.00") if len((job.description or "").strip()) >= 120 else Decimal("1.00")

    ev_count = len(evidences)
    if ev_count >= 2:
        ev_pts = Decimal("4.00")
    elif ev_count == 1:
        ev_pts = Decimal("2.50")
    else:
        ev_pts = Decimal("0.00")

    missing_info = analysis_json.get("missing_information")
    missing_count = len(missing_info) if isinstance(missing_info, list) else 0
    penalty = min(Decimal("4.00"), Decimal(missing_count))

    total = _clamp(_q2(deliv_pts + dur_pts + desc_pts + ev_pts - penalty), Decimal("0.00"), Decimal("20.00"))
    return total, {
        "deliverable_count": deliverable_count,
        "has_duration": has_duration,
        "evidence_count": ev_count,
        "missing_information_count": missing_count,
    }


def _score_demand(
    job: Job,
    analysis_json: dict[str, Any],
    evidences: Sequence[JobEvidence],
) -> tuple[Decimal, dict[str, Any]]:
    raw_demand = str(analysis_json.get("demand_type") or "").strip().upper()
    demand_type = job.demand_type
    if demand_type == DemandType.UNKNOWN and raw_demand in {"ACTIVE", "POTENTIAL"}:
        demand_type = DemandType(raw_demand)

    has_demand_evidence = any(
        ev.evidence_type in {"demand_signal", "hiring_status", "contract_type"}
        for ev in evidences
    )
    if demand_type == DemandType.ACTIVE:
        pts = Decimal("15.00") if (has_demand_evidence or job.hiring_status == HiringStatus.OPEN or len(evidences) >= 1) else Decimal("12.00")
    elif demand_type == DemandType.POTENTIAL:
        pts = Decimal("11.00") if len(evidences) >= 1 else Decimal("8.00")
    else:
        pts = Decimal("5.00") if len(evidences) >= 1 else Decimal("4.00")

    return _clamp(_q2(pts), Decimal("0.00"), Decimal("15.00")), {
        "demand_type": demand_type.value,
        "has_demand_evidence": has_demand_evidence,
    }


def _score_budget(
    job: Job,
    analysis_json: dict[str, Any],
) -> tuple[Decimal, dict[str, Any]]:
    budget_obj = analysis_json.get("budget") if isinstance(analysis_json.get("budget"), dict) else {}
    raw_status = str(budget_obj.get("status") or "").strip().upper()
    has_numeric = (
        job.budget_min is not None
        or job.budget_max is not None
        or budget_obj.get("min") is not None
        or budget_obj.get("max") is not None
    )

    if job.budget_status == BudgetStatus.KNOWN or raw_status == "KNOWN" or has_numeric:
        has_both_bounds = (
            (job.budget_min is not None and job.budget_max is not None)
            or (budget_obj.get("min") is not None and budget_obj.get("max") is not None)
        )
        has_currency = bool(job.budget_currency or budget_obj.get("currency"))
        pts = Decimal("15.00") if (has_both_bounds or (has_numeric and has_currency)) else Decimal("13.00")
        return pts, {"budget_status": BudgetStatus.KNOWN.value, "neutral_unknown_applied": False}

    # Unknown budget NEVER gets 0 and NEVER causes rejection solely for unknown budget.
    return BUDGET_UNKNOWN_NEUTRAL_SCORE, {
        "budget_status": job.budget_status.value if hasattr(job.budget_status, "value") else BudgetStatus.UNKNOWN.value,
        "neutral_unknown_applied": True,
    }


def _score_contact(
    job: Job,
    contacts: Sequence[Contact],
) -> tuple[Decimal, dict[str, Any]]:
    statuses: list[ContactStatus] = []
    for contact in contacts:
        status = contact.contact_status
        if not isinstance(status, ContactStatus):
            try:
                status = ContactStatus(str(status))
            except ValueError:
                continue
        statuses.append(status)

    if ContactStatus.GMAIL_READY in statuses or job.contact_status == ContactStatus.GMAIL_READY:
        return Decimal("10.00"), {"contact_status": ContactStatus.GMAIL_READY.value}
    if ContactStatus.PLATFORM_ONLY in statuses or job.contact_status == ContactStatus.PLATFORM_ONLY:
        return Decimal("4.00"), {"contact_status": ContactStatus.PLATFORM_ONLY.value}
    if ContactStatus.REJECTED in statuses or job.contact_status == ContactStatus.REJECTED:
        return Decimal("0.00"), {"contact_status": ContactStatus.REJECTED.value}
    return Decimal("0.00"), {"contact_status": "UNKNOWN"}


def _score_delivery_fit(
    job: Job,
    analysis_json: dict[str, Any],
) -> tuple[Decimal, dict[str, Any]]:
    if job.remote_status == RemoteStatus.REMOTE:
        remote_pts = Decimal("4.00")
    elif job.remote_status == RemoteStatus.UNKNOWN:
        remote_pts = Decimal("2.00")
    elif job.remote_status == RemoteStatus.HYBRID:
        remote_pts = Decimal("1.00")
    else:
        remote_pts = Decimal("0.00")

    if job.engagement_type in _QUALIFYING_ENGAGEMENT_TYPES:
        eng_pts = Decimal("3.00")
    elif job.engagement_type == EngagementType.UNKNOWN:
        eng_pts = Decimal("1.50")
    else:
        eng_pts = Decimal("0.00")

    duration_obj = analysis_json.get("duration") if isinstance(analysis_json.get("duration"), dict) else {}
    max_days = job.duration_max_days if job.duration_max_days is not None else duration_obj.get("max_days")
    if max_days is not None:
        dur_pts = Decimal("3.00") if int(max_days) <= 56 else Decimal("1.00")
    else:
        dur_pts = Decimal("1.50")

    risk_penalty = Decimal("0.00")
    risks = analysis_json.get("risks")
    if isinstance(risks, list):
        for risk in risks:
            if not isinstance(risk, dict):
                continue
            sev = str(risk.get("severity") or "").strip().lower()
            if sev == "critical":
                risk_penalty += Decimal("4.00")
            elif sev == "high":
                risk_penalty += Decimal("2.00")

    score = _clamp(_q2(remote_pts + eng_pts + dur_pts - risk_penalty), Decimal("0.00"), Decimal("10.00"))
    return score, {
        "remote_status": job.remote_status.value,
        "engagement_type": job.engagement_type.value,
        "max_days": max_days,
        "risk_penalty": float(risk_penalty),
    }


def compute_job_score(
    job: Job,
    *,
    analysis: JobAnalysis | None = None,
    evidences: Sequence[JobEvidence] = (),
    capabilities: Sequence[Capability] = (),
    contacts: Sequence[Contact] = (),
    score_version: str = SCORE_VERSION,
    rule_version: str = RULE_VERSION,
) -> ScoringBreakdownResult:
    """Compute the deterministic 100-point rubric score and disposition."""
    analysis_json: dict[str, Any] = (
        dict(analysis.result_json)
        if analysis is not None and isinstance(analysis.result_json, dict)
        else {}
    )

    skill_fit, skill_detail = _score_skill_fit(job, analysis_json, capabilities)
    scope, scope_detail = _score_scope_clarity(job, analysis_json, evidences)
    demand, demand_detail = _score_demand(job, analysis_json, evidences)
    budget, budget_detail = _score_budget(job, analysis_json)
    contact, contact_detail = _score_contact(job, contacts)
    delivery, delivery_detail = _score_delivery_fit(job, analysis_json)

    total = _clamp(
        _q2(skill_fit + scope + demand + budget + contact + delivery),
        Decimal("0.00"),
        Decimal("100.00"),
    )

    if total >= Decimal("80.00"):
        disposition = Disposition.PRIORITY
    elif total >= Decimal("60.00"):
        disposition = Disposition.REVIEW
    else:
        disposition = Disposition.REJECT

    hard_findings = detect_hard_reject_rules(
        title=job.title,
        description=job.description,
        country_code=job.country_code,
        location_text=job.location_text,
        remote_status=job.remote_status,
        engagement_type=job.engagement_type,
    )
    hard_rules = list(dict.fromkeys(f.rule_code for f in hard_findings))
    if job.hiring_status in _CLOSED_HIRING_STATUSES:
        hard_rules.append(f"HIRING_{job.hiring_status.value}")

    hard_override_rejected = bool(hard_rules)
    if hard_override_rejected:
        disposition = Disposition.REJECT

    reason_json: dict[str, Any] = {
        "score_version": score_version,
        "rule_version": rule_version,
        "hard_override_rejected": hard_override_rejected,
        "hard_rejection_rules": hard_rules,
        "components": {
            "skill_fit": {"score": float(skill_fit), "max": 30, **skill_detail},
            "scope_clarity": {"score": float(scope), "max": 20, **scope_detail},
            "demand_evidence": {"score": float(demand), "max": 15, **demand_detail},
            "budget_transparency": {"score": float(budget), "max": 15, **budget_detail},
            "valid_gmail_contact": {"score": float(contact), "max": 10, **contact_detail},
            "delivery_fit": {"score": float(delivery), "max": 10, **delivery_detail},
        },
    }

    return ScoringBreakdownResult(
        score_version=score_version,
        rule_version=rule_version,
        total_score=total,
        skill_fit_score=skill_fit,
        scope_score=scope,
        demand_score=demand,
        budget_score=budget,
        contact_score=contact,
        delivery_fit_score=delivery,
        disposition=disposition,
        hard_rejection_rules=hard_rules,
        reason_json=reason_json,
    )
