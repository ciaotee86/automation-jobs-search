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
    DeliveryMode,
    DemandType,
    Disposition,
    DurationBucket,
    EligibilityStatus,
    EngagementModel,
    EngagementType,
    HiringStatus,
    RemoteStatus,
)
from backend.db.models.job import Job, JobAnalysis, JobEvidence
from backend.db.models.outreach import Contact
from backend.modules.eligibility.rules import (
    detect_contract_to_hire,
    detect_hard_reject_rules,
    has_freelance_evidence,
)

SCORE_VERSION = "score-rubric.v1"
RULE_VERSION = "eligibility-rules.v1"
SCORE_VERSION_V2 = "score-rubric.v2"
RULE_VERSION_V2 = "eligibility-rules.v2"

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
    demand_type = job.demand_type or DemandType.UNKNOWN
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


def _norm_enum_str(val: Any) -> str | None:
    if val is None:
        return None
    if hasattr(val, "value"):
        return str(val.value).strip().lower()
    cleaned = str(val).strip().lower()
    return cleaned or None


def _is_confirmed_freelance(
    job: Job,
    analysis_json: dict[str, Any],
) -> bool:
    eng_model = _norm_enum_str(job.engagement_model) or _norm_enum_str(
        analysis_json.get("engagement_model")
    )
    if eng_model == "employee" or job.engagement_type == EngagementType.FULL_TIME:
        return False
    if eng_model in {"freelance_project", "freelance_contract"}:
        return True
    if job.engagement_type in {EngagementType.FREELANCE, EngagementType.PROJECT}:
        return True
    if has_freelance_evidence(f"{job.title}\n{job.description}") is not None:
        return True
    freelance_ev = analysis_json.get("freelance_evidence")
    if isinstance(freelance_ev, list) and len(freelance_ev) > 0:
        return True
    return False


def _evaluate_hard_exclusions(
    job: Job,
    analysis_json: dict[str, Any],
) -> list[str]:
    hard_findings = detect_hard_reject_rules(
        title=job.title,
        description=job.description,
        country_code=job.country_code,
        location_text=job.location_text,
        remote_status=job.remote_status,
        engagement_type=job.engagement_type,
        duration_min_days=job.duration_min_days,
        duration_max_days=job.duration_max_days,
        duration_bucket=job.duration_bucket,
        engagement_model=job.engagement_model,
        delivery_mode=job.delivery_mode,
    )
    hard_rules = list(dict.fromkeys(f.rule_code for f in hard_findings))
    if job.hiring_status in _CLOSED_HIRING_STATUSES:
        hard_rules.append(f"HIRING_{job.hiring_status.value}")

    if job.eligibility_status == EligibilityStatus.REJECT:
        if "ELIGIBILITY_REJECT" not in hard_rules:
            hard_rules.append("ELIGIBILITY_REJECT")

    ai_eng_model = _norm_enum_str(analysis_json.get("engagement_model")) or _norm_enum_str(
        job.engagement_model
    )
    if ai_eng_model == "employee" and "FULL_TIME_ROLE" not in hard_rules:
        hard_rules.append("AI_ENGAGEMENT_EMPLOYEE")

    ai_emp_term = _norm_enum_str(analysis_json.get("employment_term")) or _norm_enum_str(
        job.employment_term
    )
    if ai_emp_term in {"ongoing", "permanent"}:
        code = f"AI_TERM_{ai_emp_term.upper()}"
        if code not in hard_rules:
            hard_rules.append(code)

    ai_scope = _norm_enum_str(analysis_json.get("scope_type")) or _norm_enum_str(job.scope_type)
    if ai_scope == "ongoing_responsibilities" and "AI_ONGOING_RESPONSIBILITIES" not in hard_rules:
        hard_rules.append("AI_ONGOING_RESPONSIBILITIES")

    ai_dur_bucket = _norm_enum_str(analysis_json.get("duration_bucket")) or _norm_enum_str(
        job.duration_bucket
    )
    if ai_dur_bucket == "over_8_weeks" and "DURATION_OVER_8_WEEKS" not in hard_rules:
        hard_rules.append("DURATION_OVER_8_WEEKS")

    ai_delivery = _norm_enum_str(analysis_json.get("delivery_mode")) or _norm_enum_str(
        job.delivery_mode
    )
    if ai_delivery in {"onsite", "hybrid"}:
        code = "ONSITE_REQUIRED" if ai_delivery == "onsite" else "HYBRID_REQUIRED"
        if code not in hard_rules:
            hard_rules.append(code)

    return hard_rules


def _score_delivery_fit(
    job: Job,
    analysis_json: dict[str, Any],
    *,
    score_version: str = SCORE_VERSION,
    is_freelance: bool | None = None,
) -> tuple[Decimal, dict[str, Any]]:
    confirmed_freelance = (
        is_freelance if is_freelance is not None else _is_confirmed_freelance(job, analysis_json)
    )
    dur_bucket_val = _norm_enum_str(job.duration_bucket) or _norm_enum_str(
        analysis_json.get("duration_bucket")
    )
    delivery_val = _norm_enum_str(job.delivery_mode) or _norm_enum_str(
        analysis_json.get("delivery_mode")
    )
    is_remote = delivery_val == "remote" or job.remote_status == RemoteStatus.REMOTE

    duration_obj = analysis_json.get("duration") if isinstance(analysis_json.get("duration"), dict) else {}
    max_days = job.duration_max_days if job.duration_max_days is not None else duration_obj.get("max_days")
    min_days = job.duration_min_days if job.duration_min_days is not None else duration_obj.get("min_days")

    if score_version == SCORE_VERSION_V2:
        # Doc 08 §3: never award positive points for remote=true alone when engagement is UNKNOWN/EMPLOYEE.
        if is_remote and confirmed_freelance and job.engagement_model != EngagementModel.EMPLOYEE:
            remote_pts = Decimal("4.00")
        else:
            remote_pts = Decimal("0.00")

        eng_pts = (
            Decimal("3.00")
            if (confirmed_freelance and job.engagement_model != EngagementModel.EMPLOYEE)
            else Decimal("0.00")
        )

        if dur_bucket_val in {"micro_1_5_days", "short_1_8_weeks"} or (
            max_days is not None and int(max_days) <= 56
        ) or (min_days is not None and max_days is None and int(min_days) <= 56):
            dur_pts = Decimal("3.00")
        else:
            dur_pts = Decimal("0.00")
    else:
        # Backward-compatible v1 weights, while blocking remote/unknown inflation on unconfirmed UNKNOWN/bare CONTRACT/PART_TIME listings (T11).
        if (
            job.engagement_type
            in {EngagementType.UNKNOWN, EngagementType.CONTRACT, EngagementType.PART_TIME}
            and not confirmed_freelance
        ):
            remote_pts = Decimal("0.00")
            eng_pts = Decimal("0.00")
        else:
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
            else:
                eng_pts = Decimal("0.00")

        if max_days is not None:
            dur_pts = Decimal("3.00") if int(max_days) <= 56 else Decimal("1.00")
        elif dur_bucket_val in {"micro_1_5_days", "short_1_8_weeks"}:
            dur_pts = Decimal("3.00")
        else:
            dur_pts = Decimal("1.50") if confirmed_freelance else Decimal("0.00")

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
        "remote_status": (
            job.remote_status.value
            if job.remote_status is not None
            else RemoteStatus.UNKNOWN.value
        ),
        "delivery_mode": delivery_val or DeliveryMode.UNKNOWN.value,
        "engagement_type": (
            job.engagement_type.value
            if job.engagement_type is not None
            else EngagementType.UNKNOWN.value
        ),
        "engagement_model": (
            job.engagement_model.value
            if job.engagement_model is not None
            else EngagementModel.UNKNOWN.value
        ),
        "confirmed_freelance": confirmed_freelance,
        "duration_bucket": dur_bucket_val or DurationBucket.UNKNOWN.value,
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
    """Compute the deterministic 100-point rubric score and disposition (hard exclusions first)."""
    analysis_json: dict[str, Any] = (
        dict(analysis.result_json)
        if analysis is not None and isinstance(analysis.result_json, dict)
        else {}
    )

    # 1. Run hard exclusions FIRST before disposition qualification.
    hard_rules = _evaluate_hard_exclusions(job, analysis_json)
    hard_override_rejected = bool(hard_rules)
    confirmed_freelance = _is_confirmed_freelance(job, analysis_json)

    skill_fit, skill_detail = _score_skill_fit(job, analysis_json, capabilities)
    scope, scope_detail = _score_scope_clarity(job, analysis_json, evidences)
    demand, demand_detail = _score_demand(job, analysis_json, evidences)
    budget, budget_detail = _score_budget(job, analysis_json)
    contact, contact_detail = _score_contact(job, contacts)
    delivery, delivery_detail = _score_delivery_fit(
        job,
        analysis_json,
        score_version=score_version,
        is_freelance=confirmed_freelance,
    )

    total = _clamp(
        _q2(skill_fit + scope + demand + budget + contact + delivery),
        Decimal("0.00"),
        Decimal("100.00"),
    )

    review_cap_reasons: list[str] = []
    if hard_override_rejected:
        disposition = Disposition.REJECT
    else:
        if total >= Decimal("80.00"):
            disposition = Disposition.PRIORITY
        elif total >= Decimal("60.00"):
            disposition = Disposition.REVIEW
        else:
            disposition = Disposition.REJECT

        # CRITICAL Disposition Cap (Doc 05 §2 & Doc 11 T09, T11):
        duration_obj = (
            analysis_json.get("duration")
            if isinstance(analysis_json.get("duration"), dict)
            else {}
        )
        has_duration_bounds = (
            job.duration_min_days is not None
            or job.duration_max_days is not None
            or duration_obj.get("min_days") is not None
            or duration_obj.get("max_days") is not None
        )
        dur_bucket_val = _norm_enum_str(job.duration_bucket) or _norm_enum_str(
            analysis_json.get("duration_bucket")
        )
        has_known_duration = has_duration_bounds or (
            dur_bucket_val in {"micro_1_5_days", "short_1_8_weeks", "over_8_weeks"}
        )

        if not confirmed_freelance:
            review_cap_reasons.append("ENGAGEMENT_MODEL_UNCONFIRMED")
        if not has_known_duration:
            review_cap_reasons.append("DURATION_UNKNOWN")
        if detect_contract_to_hire(f"{job.title}\n{job.description}") is not None:
            review_cap_reasons.append("CONTRACT_TO_HIRE_SIGNAL")
        if score_version == SCORE_VERSION_V2 and job.eligibility_status == EligibilityStatus.REVIEW:
            review_cap_reasons.append("ELIGIBILITY_STATUS_REVIEW")

        if disposition == Disposition.PRIORITY and review_cap_reasons:
            disposition = Disposition.REVIEW

    reason_json: dict[str, Any] = {
        "score_version": score_version,
        "rule_version": rule_version,
        "hard_override_rejected": hard_override_rejected,
        "hard_rejection_rules": hard_rules,
        "review_cap_reasons": review_cap_reasons,
        "confirmed_freelance": confirmed_freelance,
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
