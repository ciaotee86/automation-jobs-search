"""System settings and fail-closed safety switch routes."""

from __future__ import annotations

import contextlib
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.apps.api.deps import get_current_operator, get_db, get_request_id
from backend.apps.api.schemas import (
    ApiResponse,
    GeminiPoolSlotStatusData,
    OperatorProfile,
    SettingsPatchRequest,
    SettingsStateData,
    envelope,
)
from backend.core.config import Settings, get_settings
from backend.core.errors import PolicyViolationError, SendBlockedError
from backend.db.models import SystemSetting
from backend.integrations.gemini.pool import build_gemini_client
from backend.modules.audit.service import record_audit_event
from backend.modules.queueing.redis_client import RedisClientWrapper

router = APIRouter(prefix="/settings", tags=["Settings"])

_SENSITIVE_KEY_FRAGMENTS = (
    "secret",
    "token",
    "password",
    "api_key",
    "apikey",
    "private_key",
    "credential",
    "encryption_key",
)

_PROTECTED_CONTROL_QUOTA_KEYS = frozenset(
    {
        "outreach_mode",
        "outreach_global_pause",
        "discovery_paused",
        "discovery_pause",
        "ai_processing_paused",
        "ai_pause",
        "daily_send_cap",
        "outreach_daily_cap",
        "per_domain_daily_cap",
        "per_contact_cooldown_hours",
        "deep_analysis_daily_quota",
        "raw_retention_days",
        "max_follow_ups",
        "follow_up_delay_hours",
    }
)


def _is_sensitive_key(key: str) -> bool:
    lowered = key.strip().lower()
    return any(frag in lowered for frag in _SENSITIVE_KEY_FRAGMENTS)


def _setting_key_attr() -> str:
    return "key" if hasattr(SystemSetting, "key") else "setting_key"


def _setting_val_attr() -> str:
    if hasattr(SystemSetting, "value_json"):
        return "value_json"
    if hasattr(SystemSetting, "value"):
        return "value"
    return "value_text"


def _extract_value(raw: Any) -> Any:
    if isinstance(raw, dict) and "value" in raw and len(raw) == 1:
        return raw["value"]
    return raw


async def _load_ai_key_pool(settings: Settings) -> list[GeminiPoolSlotStatusData]:
    """Read masked Gemini key pool status from Redis/tracker without exposing secrets."""
    if not settings.get_gemini_api_keys():
        return await build_gemini_client(settings).get_pool_status()

    wrapper = RedisClientWrapper(settings.redis_url, connect_timeout=1.0, socket_timeout=1.0)
    try:
        pool_client = build_gemini_client(settings, redis_client=wrapper)
        return await pool_client.get_pool_status()
    finally:
        with contextlib.suppress(Exception):
            await wrapper.close()


def _build_settings_state(
    settings: Settings,
    db_rows: list[SystemSetting],
    *,
    ai_key_pool: list[GeminiPoolSlotStatusData] | None = None,
) -> SettingsStateData:
    key_attr = _setting_key_attr()
    val_attr = _setting_val_attr()
    overrides: dict[str, Any] = {}
    for row in db_rows:
        key = str(getattr(row, key_attr))
        if _is_sensitive_key(key):
            continue
        overrides[key] = _extract_value(getattr(row, val_attr))

    # Fail-closed resolution: env gate GMAIL_MCP_ALLOW_SEND=false overrides any DB setting
    raw_mode = str(overrides.get("outreach_mode", settings.outreach_mode)).strip().lower()
    if raw_mode == "controlled_auto":
        raw_mode = "auto"
    if raw_mode not in {"shadow", "approval", "auto"}:
        raw_mode = "shadow"
    if not settings.gmail_mcp_allow_send:
        effective_mode = "shadow"
    else:
        effective_mode = raw_mode

    outreach_global_pause = bool(
        settings.outreach_global_pause
        or overrides.get("outreach_global_pause", True)
    )

    effective_send_enabled = (
        effective_mode in {"approval", "auto"}
        and settings.gmail_mcp_allow_send is True
        and outreach_global_pause is False
    )

    db_discovery_pause = overrides.get(
        "discovery_paused", overrides.get("discovery_pause", False)
    )
    db_ai_pause = overrides.get(
        "ai_processing_paused", overrides.get("ai_pause", False)
    )
    discovery_paused = bool(settings.discovery_pause or db_discovery_pause)
    ai_paused = bool(settings.ai_pause or db_ai_pause)

    return SettingsStateData(
        outreach_mode=effective_mode,  # type: ignore[arg-type]
        gmail_mcp_allow_send=settings.gmail_mcp_allow_send,
        effective_send_enabled=effective_send_enabled,
        outreach_global_pause=outreach_global_pause,
        discovery_pause=discovery_paused,
        ai_pause=ai_paused,
        deep_analysis_daily_quota=int(overrides.get("deep_analysis_daily_quota", settings.deep_analysis_daily_quota)),
        outreach_daily_cap=int(overrides.get("daily_send_cap", overrides.get("outreach_daily_cap", 5))),
        source_default_rate_limit_rpm=int(
            overrides.get("source_default_rate_limit_rpm", settings.source_default_rate_limit_rpm)
        ),
        raw_retention_days=int(overrides.get("raw_retention_days", settings.raw_retention_days)),
        timezone=str(overrides.get("timezone", settings.timezone)),
        language_preference=str(overrides.get("language_preference", settings.language_preference)),
        gemini_rotation_strategy=settings.gemini_rotation_strategy,
        ai_key_pool=ai_key_pool if ai_key_pool is not None else [],
        persisted_overrides=overrides,
    )


@router.get("", response_model=ApiResponse[SettingsStateData])
async def get_system_settings(
    request: Request,
    _operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    """Return current operational settings and fail-closed outreach gate posture."""
    rows = list((await db.execute(select(SystemSetting))).scalars().all())
    pool_status = await _load_ai_key_pool(settings)
    state = _build_settings_state(settings, rows, ai_key_pool=pool_status)
    return envelope(request, state.model_dump(mode="json"))


@router.patch("", response_model=ApiResponse[SettingsStateData])
async def patch_system_settings(
    request: Request,
    body: SettingsPatchRequest,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    """Update operational switches/quotas with fail-closed safety checks and audit trail."""
    rows = list((await db.execute(select(SystemSetting))).scalars().all())
    pool_status = await _load_ai_key_pool(settings)
    before_state = _build_settings_state(settings, rows, ai_key_pool=pool_status)

    updates: dict[str, Any] = {}
    if body.extra_settings:
        for k, v in body.extra_settings.items():
            lowered_k = k.strip().lower()
            if _is_sensitive_key(k):
                raise PolicyViolationError(
                    "Plaintext secrets and credentials cannot be stored in system_settings.",
                    details={"rejected_key": k},
                )
            if lowered_k in {"gmail_allow_send", "gmail_mcp_allow_send"}:
                raise SendBlockedError(
                    "Environment-level send gate cannot be overridden via system_settings.",
                    details={"rejected_key": k},
                )
            if lowered_k in _PROTECTED_CONTROL_QUOTA_KEYS:
                raise PolicyViolationError(
                    "Protected control and quota keys cannot be modified via extra_settings.",
                    details={"rejected_key": k},
                )
            updates[k] = v

    if body.outreach_mode is not None:
        if body.outreach_mode != "shadow" and not settings.gmail_mcp_allow_send:
            raise SendBlockedError(
                "Cannot switch out of Shadow Mode while GMAIL_MCP_ALLOW_SEND is false.",
                details={"requested_mode": body.outreach_mode},
            )
        if body.outreach_mode == "auto" and not body.confirm_high_risk:
            raise PolicyViolationError(
                "Controlled Auto mode requires confirm_high_risk=true and explicit Gate D approval.",
                details={"requested_mode": "auto"},
            )
        updates["outreach_mode"] = body.outreach_mode

    target_mode = updates.get("outreach_mode", before_state.outreach_mode)
    if body.outreach_global_pause is not None:
        if body.outreach_global_pause is False and settings.outreach_global_pause:
            raise SendBlockedError(
                "Cannot unpause global outreach while OUTREACH_GLOBAL_PAUSE=true is enforced by environment.",
            )
        if body.outreach_global_pause is False and (
            not settings.gmail_mcp_allow_send or target_mode == "shadow"
        ):
            raise SendBlockedError(
                "Cannot unpause global outreach while Shadow Mode or GMAIL_MCP_ALLOW_SEND=false is active.",
            )
        updates["outreach_global_pause"] = body.outreach_global_pause

    if body.discovery_pause is not None:
        if body.discovery_pause is False and settings.discovery_pause:
            raise PolicyViolationError(
                "Cannot unpause discovery while DISCOVERY_PAUSE=true is enforced by environment.",
                details={"field": "discovery_pause"},
            )
        updates["discovery_paused"] = body.discovery_pause
    if body.ai_pause is not None:
        if body.ai_pause is False and settings.ai_pause:
            raise PolicyViolationError(
                "Cannot unpause AI processing while AI_PAUSE=true is enforced by environment.",
                details={"field": "ai_pause"},
            )
        updates["ai_processing_paused"] = body.ai_pause
    if body.outreach_daily_cap is not None:
        updates["daily_send_cap"] = body.outreach_daily_cap

    for field_name in (
        "deep_analysis_daily_quota",
        "source_default_rate_limit_rpm",
        "raw_retention_days",
        "timezone",
        "language_preference",
    ):
        val = getattr(body, field_name)
        if val is not None:
            updates[field_name] = val

    key_attr = _setting_key_attr()
    val_attr = _setting_val_attr()
    existing_by_key = {str(getattr(row, key_attr)): row for row in rows}

    for k, v in updates.items():
        stored_val = {"value": v} if val_attr == "value_json" else v
        if k in existing_by_key:
            row = existing_by_key[k]
            setattr(row, val_attr, stored_val)
            if hasattr(row, "version"):
                setattr(row, "version", int(getattr(row, "version") or 1) + 1)
            if hasattr(row, "updated_by"):
                setattr(row, "updated_by", operator.username)
        else:
            kwargs: dict[str, Any] = {key_attr: k, val_attr: stored_val}
            if hasattr(SystemSetting, "version"):
                kwargs["version"] = 1
            if hasattr(SystemSetting, "updated_by"):
                kwargs["updated_by"] = operator.username
            row = SystemSetting(**kwargs)
            db.add(row)
            existing_by_key[k] = row

    await db.flush()
    refreshed_rows = list((await db.execute(select(SystemSetting))).scalars().all())
    after_state = _build_settings_state(settings, refreshed_rows, ai_key_pool=pool_status)

    await record_audit_event(
        db,
        actor_type="OPERATOR",
        actor_id=operator.username,
        action="UPDATE_SETTINGS",
        entity_type="system_settings",
        entity_id="global",
        before_json=before_state.model_dump(mode="json", exclude={"persisted_overrides"}),
        after_json=after_state.model_dump(mode="json", exclude={"persisted_overrides"}),
        reason=body.reason,
        correlation_id=get_request_id(request),
    )
    await db.commit()
    return envelope(request, after_state.model_dump(mode="json"))
