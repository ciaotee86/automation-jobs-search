"""Multi-key Gemini API rotation pool, Redis quota cooldown tracker, and model fallback."""

from __future__ import annotations

import asyncio
import inspect
import json
import math
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from backend.core.config import Settings, get_settings
from backend.core.errors import PolicyViolationError
from backend.core.logging import get_logger
from backend.integrations.gemini.client import (
    GeminiClient,
    GeminiProviderError,
    GeminiRequest,
    GeminiResponse,
    GoogleGenAIClient,
    classify_gemini_exception,
)
from backend.integrations.gemini.prompt_guard import assert_no_secrets_in_payload
from pydantic import BaseModel, Field

logger = get_logger(__name__)

_SLOT_KEY_PREFIX = "ai_pool:slot:"
_RR_CURSOR_KEY = "ai_pool:rr_cursor"
_DEFAULT_TRANSIENT_COOLDOWN_SECONDS = 30
_INVALID_KEY_DISABLE_SECONDS = 86_400

GeminiPoolSlotStateLiteral = Literal["active", "cooldown", "disabled", "unconfigured"]


class GeminiPoolSlotStatusData(BaseModel):
    """Read-only status of a single Gemini API key pool slot (never exposes raw secrets)."""

    slot_id: str
    masked_key: str
    model: str
    status: GeminiPoolSlotStateLiteral
    cooldown_remaining_seconds: int = Field(default=0, ge=0)
    last_error_code: str | None = None


def mask_api_key(key: str) -> str:
    """Return a non-reversible masked key showing at most the final 4 characters."""
    cleaned = (key or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 4:
        return "..."
    return f"...{cleaned[-4:]}"


@dataclass(slots=True, frozen=True)
class SlotQuotaState:
    """Current quota/cooldown posture for a single pool slot."""

    status: Literal["active", "cooldown", "disabled"]
    cooldown_remaining_seconds: int = 0
    last_error_code: str | None = None


class _FallbackQuotaState:
    """Process-local mutable fallback state shared across worker ticks when Redis is down."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.memory_slots: dict[str, dict[str, Any]] = {}
        self.memory_rr_cursor: int = 0
        self.redis_down_until: float = 0.0


class GeminiQuotaTracker:
    """Tracks per-slot cooldowns, invalid-key disables, and round-robin cursors.

    Uses Redis (`ai_pool:slot:{slot_id}` with TTL and `ai_pool:rr_cursor`) when
    available and falls back transparently to a thread-safe in-memory TTL store.
    """

    def __init__(
        self,
        redis_client: Any | None = None,
        *,
        redis_timeout_seconds: float = 1.5,
        fallback_state: _FallbackQuotaState | None = None,
    ) -> None:
        self._redis = redis_client
        self._redis_timeout = max(0.05, float(redis_timeout_seconds))
        self._fallback_state = fallback_state or _FallbackQuotaState()
        self._lock = self._fallback_state.lock
        self._memory_slots = self._fallback_state.memory_slots

    def _redis_available(self) -> bool:
        return (
            self._redis is not None
            and time.monotonic() >= self._fallback_state.redis_down_until
        )

    def _trip_redis_circuit(self, exc: Exception) -> None:
        self._fallback_state.redis_down_until = time.monotonic() + 30.0
        logger.warning(
            "GeminiQuotaTracker Redis unavailable; using in-memory fallback",
            extra={"error_type": type(exc).__name__},
        )

    async def _redis_get(self, key: str) -> str | None:
        return await asyncio.wait_for(self._redis.get(key), timeout=self._redis_timeout)

    async def _redis_set(self, key: str, value: str, *, ttl_seconds: int) -> None:
        await asyncio.wait_for(
            self._redis.set(key, value, ex=ttl_seconds),
            timeout=self._redis_timeout,
        )

    async def _redis_incr(self, key: str) -> int:
        if hasattr(self._redis, "incr"):
            val = await asyncio.wait_for(self._redis.incr(key), timeout=self._redis_timeout)
            return int(val)
        if hasattr(self._redis, "get_client"):
            raw_client = self._redis.get_client()
            val = await asyncio.wait_for(raw_client.incr(key), timeout=self._redis_timeout)
            return int(val)
        raise AttributeError("Redis client does not support incr().")

    def _get_memory_slot(self, slot_id: str) -> SlotQuotaState:
        now = time.time()
        with self._lock:
            entry = self._memory_slots.get(slot_id)
            if not entry:
                return SlotQuotaState(status="active")
            until_ts = float(entry.get("until_ts") or 0.0)
            if until_ts <= now:
                self._memory_slots.pop(slot_id, None)
                return SlotQuotaState(status="active")
            remaining = max(1, int(math.ceil(until_ts - now)))
            status_val = entry.get("status")
            resolved_status: Literal["cooldown", "disabled"] = (
                "disabled" if status_val == "disabled" else "cooldown"
            )
            return SlotQuotaState(
                status=resolved_status,
                cooldown_remaining_seconds=remaining,
                last_error_code=entry.get("last_error_code"),
            )

    def _clear_memory_slot(self, slot_id: str) -> None:
        with self._lock:
            self._memory_slots.pop(slot_id, None)

    async def get_slot_state(self, slot_id: str) -> SlotQuotaState:
        """Return current active/cooldown/disabled state for a slot."""
        if self._redis_available():
            try:
                raw = await self._redis_get(f"{_SLOT_KEY_PREFIX}{slot_id}")
                if raw is None:
                    self._clear_memory_slot(slot_id)
                    return SlotQuotaState(status="active")
                parsed = json.loads(raw)
                until_ts = float(parsed.get("until_ts") or 0.0)
                now = time.time()
                if until_ts <= now:
                    self._clear_memory_slot(slot_id)
                    return SlotQuotaState(status="active")
                remaining = max(1, int(math.ceil(until_ts - now)))
                status_val = parsed.get("status")
                resolved_status: Literal["cooldown", "disabled"] = (
                    "disabled" if status_val == "disabled" else "cooldown"
                )
                return SlotQuotaState(
                    status=resolved_status,
                    cooldown_remaining_seconds=remaining,
                    last_error_code=parsed.get("last_error_code"),
                )
            except Exception as exc:
                self._trip_redis_circuit(exc)

        return self._get_memory_slot(slot_id)

    def _merge_slot_update(
        self,
        existing: dict[str, Any] | None,
        *,
        now: float,
        new_until: float,
        new_status: Literal["cooldown", "disabled"],
        new_error_code: str,
        current_until: float,
        current_status: Literal["cooldown", "disabled"],
        current_error_code: str,
    ) -> tuple[float, Literal["cooldown", "disabled"], str]:
        if not existing:
            return current_until, current_status, current_error_code
        existing_until = float(existing.get("until_ts") or 0.0)
        if existing_until <= now:
            return current_until, current_status, current_error_code
        existing_status: Literal["cooldown", "disabled"] = (
            "disabled" if existing.get("status") == "disabled" else "cooldown"
        )
        existing_error = str(existing.get("last_error_code") or "") or current_error_code

        effective_until = max(current_until, existing_until)
        effective_status: Literal["cooldown", "disabled"] = (
            "disabled"
            if (current_status == "disabled" or existing_status == "disabled")
            else "cooldown"
        )
        if existing_until > current_until:
            effective_error = existing_error
        elif existing_status == "disabled" and new_status != "disabled":
            effective_error = existing_error
        else:
            effective_error = new_error_code
        return effective_until, effective_status, effective_error

    async def _write_slot_state(
        self,
        slot_id: str,
        *,
        status: Literal["cooldown", "disabled"],
        ttl_seconds: int,
        error_code: str,
    ) -> None:
        ttl = max(1, int(ttl_seconds))
        now = time.time()
        new_until = now + ttl
        effective_until = new_until
        effective_status: Literal["cooldown", "disabled"] = status
        effective_error_code = error_code

        with self._lock:
            mem_existing = self._memory_slots.get(slot_id)
            effective_until, effective_status, effective_error_code = self._merge_slot_update(
                mem_existing,
                now=now,
                new_until=new_until,
                new_status=status,
                new_error_code=error_code,
                current_until=effective_until,
                current_status=effective_status,
                current_error_code=effective_error_code,
            )

        redis_key = f"{_SLOT_KEY_PREFIX}{slot_id}"
        if self._redis_available():
            try:
                raw_existing = await self._redis_get(redis_key)
                if raw_existing:
                    parsed_existing = json.loads(raw_existing)
                    if isinstance(parsed_existing, dict):
                        effective_until, effective_status, effective_error_code = (
                            self._merge_slot_update(
                                parsed_existing,
                                now=now,
                                new_until=new_until,
                                new_status=status,
                                new_error_code=error_code,
                                current_until=effective_until,
                                current_status=effective_status,
                                current_error_code=effective_error_code,
                            )
                        )
            except Exception as exc:
                self._trip_redis_circuit(exc)

        if effective_until <= new_until:
            effective_until = new_until
            effective_ttl = ttl
        else:
            effective_ttl = max(ttl, int(math.ceil(effective_until - now)))

        payload = {
            "status": effective_status,
            "until_ts": effective_until,
            "last_error_code": effective_error_code,
        }
        with self._lock:
            self._memory_slots[slot_id] = payload

        if self._redis_available():
            try:
                await self._redis_set(
                    redis_key,
                    json.dumps(payload),
                    ttl_seconds=effective_ttl,
                )
            except Exception as exc:
                self._trip_redis_circuit(exc)

    async def mark_cooldown(
        self,
        slot_id: str,
        *,
        ttl_seconds: int,
        error_code: str,
    ) -> None:
        """Put a slot into temporary cooldown without shortening an active longer window."""
        await self._write_slot_state(
            slot_id,
            status="cooldown",
            ttl_seconds=ttl_seconds,
            error_code=error_code,
        )

    async def mark_disabled(
        self,
        slot_id: str,
        *,
        ttl_seconds: int = _INVALID_KEY_DISABLE_SECONDS,
        error_code: str = "AI_KEY_INVALID",
    ) -> None:
        """Disable a slot (e.g. invalid/revoked API key) for `ttl_seconds`."""
        await self._write_slot_state(
            slot_id,
            status="disabled",
            ttl_seconds=ttl_seconds,
            error_code=error_code,
        )

    async def next_rr_index(self, pool_size: int) -> int:
        """Return the next 0-based round-robin starting slot index."""
        if pool_size <= 1:
            return 0
        if self._redis_available():
            try:
                cursor = await self._redis_incr(_RR_CURSOR_KEY)
                return (cursor - 1) % pool_size
            except Exception as exc:
                self._trip_redis_circuit(exc)

        with self._lock:
            idx = self._fallback_state.memory_rr_cursor % pool_size
            self._fallback_state.memory_rr_cursor = (
                self._fallback_state.memory_rr_cursor + 1
            ) % (pool_size * 1_000_000)
            return idx


class QuotaRotatingGeminiClient:
    """GeminiClient wrapper rotating across API key slots and optional explicit fallback models."""

    provider_name: str = "gemini"

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        api_keys: Sequence[str] | None = None,
        model: str | None = None,
        fallback_models: Sequence[str] | None = None,
        rotation_strategy: str | None = None,
        cooldown_rpm_seconds: int | None = None,
        cooldown_rpd_seconds: int | None = None,
        tracker: GeminiQuotaTracker | None = None,
        redis_client: Any | None = None,
        client_factory: Callable[..., GeminiClient] | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self.model_name = (model or self._settings.gemini_model).strip()

        raw_keys = (
            list(api_keys)
            if api_keys is not None
            else self._settings.get_gemini_api_keys()
        )
        self._api_keys: list[str] = []
        seen_keys: set[str] = set()
        for raw_key in raw_keys:
            cleaned = (raw_key or "").strip()
            if (
                cleaned
                and not cleaned.lower().startswith("replace_with_")
                and cleaned not in seen_keys
            ):
                seen_keys.add(cleaned)
                self._api_keys.append(cleaned)

        raw_fallbacks = (
            list(fallback_models)
            if fallback_models is not None
            else list(self._settings.gemini_fallback_models)
        )
        self._fallback_models: list[str] = []
        seen_models: set[str] = {self.model_name}
        for raw_model in raw_fallbacks:
            cleaned_model = (raw_model or "").strip()
            if cleaned_model and cleaned_model not in seen_models:
                seen_models.add(cleaned_model)
                self._fallback_models.append(cleaned_model)

        resolved_strategy = (
            rotation_strategy
            if rotation_strategy is not None
            else self._settings.gemini_rotation_strategy
        )
        self._rotation_strategy: Literal["sticky", "round_robin"] = (
            "round_robin"
            if str(resolved_strategy).strip().lower() == "round_robin"
            else "sticky"
        )
        self._cooldown_rpm_seconds = max(
            5,
            int(
                cooldown_rpm_seconds
                if cooldown_rpm_seconds is not None
                else self._settings.gemini_cooldown_rpm_seconds
            ),
        )
        self._cooldown_rpd_seconds = max(
            60,
            int(
                cooldown_rpd_seconds
                if cooldown_rpd_seconds is not None
                else self._settings.gemini_cooldown_rpd_seconds
            ),
        )
        self._tracker = tracker or GeminiQuotaTracker(redis_client=redis_client)
        self._client_factory = client_factory
        self._inner_clients_lock = threading.Lock()
        self._inner_clients: dict[tuple[str, str], GeminiClient] = {}

    @property
    def has_configured_keys(self) -> bool:
        """Return True if at least one non-placeholder API key is configured."""
        return len(self._api_keys) > 0

    def _build_inner_client(self, *, api_key: str, model: str) -> GeminiClient:
        if self._client_factory is None:
            cache_key = (api_key, model)
            with self._inner_clients_lock:
                cached = self._inner_clients.get(cache_key)
                if cached is None:
                    cached = GoogleGenAIClient(
                        settings=self._settings,
                        api_key=api_key,
                        model=model,
                    )
                    self._inner_clients[cache_key] = cached
                return cached

        candidate_kwargs: dict[str, Any] = {
            "settings": self._settings,
            "api_key": api_key,
            "model": model,
        }
        try:
            sig = inspect.signature(self._client_factory)
        except (TypeError, ValueError):
            return self._client_factory(api_key=api_key, model=model)

        accepts_var_kw = any(
            param.kind == inspect.Parameter.VAR_KEYWORD
            for param in sig.parameters.values()
        )
        if accepts_var_kw:
            return self._client_factory(**candidate_kwargs)

        filtered_kwargs = {
            name: val
            for name, val in candidate_kwargs.items()
            if name in sig.parameters
        }
        return self._client_factory(**filtered_kwargs)

    async def aclose(self) -> None:
        """Clear cached inner GeminiClient instances and close any implementing aclose()."""
        with self._inner_clients_lock:
            clients = list(self._inner_clients.values())
            self._inner_clients.clear()

        for inner in clients:
            aclose_fn = getattr(inner, "aclose", None)
            if callable(aclose_fn):
                try:
                    await aclose_fn()
                except Exception as exc:
                    logger.warning(
                        "Failed to close cached inner Gemini client cleanly",
                        extra={"error_type": type(exc).__name__},
                    )

    async def get_pool_status(self) -> list[GeminiPoolSlotStatusData]:
        """Return read-only masked status for all configured Gemini key slots."""
        if not self._api_keys:
            return [
                GeminiPoolSlotStatusData(
                    slot_id="gemini#1",
                    masked_key="",
                    model=self.model_name,
                    status="unconfigured",
                    cooldown_remaining_seconds=0,
                    last_error_code=None,
                )
            ]

        statuses: list[GeminiPoolSlotStatusData] = []
        for idx, key in enumerate(self._api_keys, start=1):
            slot_id = f"gemini#{idx}"
            state = await self._tracker.get_slot_state(slot_id)
            statuses.append(
                GeminiPoolSlotStatusData(
                    slot_id=slot_id,
                    masked_key=mask_api_key(key),
                    model=self.model_name,
                    status=state.status,
                    cooldown_remaining_seconds=state.cooldown_remaining_seconds,
                    last_error_code=state.last_error_code,
                )
            )
        return statuses

    async def generate_structured(self, request: GeminiRequest) -> GeminiResponse:
        """Execute structured generation across active keys and explicit fallback models."""
        assert_no_secrets_in_payload(request.system_instruction, settings=self._settings)
        assert_no_secrets_in_payload(request.user_content, settings=self._settings)

        if not self._api_keys:
            raise GeminiProviderError(
                "No Gemini API keys configured.",
                code="AI_CONFIG_ERROR",
                status_code=503,
            )

        primary_model = (request.model or self.model_name).strip()
        candidate_models = [primary_model]
        for fb_model in self._fallback_models:
            if fb_model and fb_model != primary_model:
                candidate_models.append(fb_model)

        pool_size = len(self._api_keys)
        if self._rotation_strategy == "round_robin" and pool_size > 1:
            start_idx = await self._tracker.next_rr_index(pool_size)
            ordered_indices = [(start_idx + offset) % pool_size for offset in range(pool_size)]
        else:
            ordered_indices = list(range(pool_size))

        last_error_code: str | None = None

        for candidate_model in candidate_models:
            for key_idx in ordered_indices:
                key = self._api_keys[key_idx]
                base_slot_id = f"gemini#{key_idx + 1}"
                model_slot_id = (
                    base_slot_id
                    if candidate_model == self.model_name
                    else f"{base_slot_id}:{candidate_model}"
                )

                base_state = await self._tracker.get_slot_state(base_slot_id)
                if base_state.status == "disabled":
                    last_error_code = base_state.last_error_code or last_error_code
                    continue

                slot_state = (
                    base_state
                    if model_slot_id == base_slot_id
                    else await self._tracker.get_slot_state(model_slot_id)
                )
                if slot_state.status in {"cooldown", "disabled"}:
                    last_error_code = slot_state.last_error_code or last_error_code
                    continue

                inner_client = self._build_inner_client(api_key=key, model=candidate_model)
                attempt_request = request.model_copy(update={"model": candidate_model})
                masked = mask_api_key(key)

                try:
                    response = await inner_client.generate_structured(attempt_request)
                    if response.model != candidate_model:
                        response = response.model_copy(update={"model": candidate_model})
                    return response
                except PolicyViolationError:
                    raise
                except Exception as exc:
                    err = (
                        exc
                        if isinstance(exc, GeminiProviderError)
                        else classify_gemini_exception(
                            exc,
                            settings=self._settings,
                            model=candidate_model,
                            api_key=key,
                        )
                    )
                    last_error_code = err.code

                    if err.code in {
                        "AI_BAD_REQUEST",
                        "AI_SECRET_LEAK_BLOCKED",
                        "AI_INVALID_JSON",
                        "AI_MODEL_NOT_FOUND",
                        "AI_CONFIG_ERROR",
                    }:
                        raise err from exc

                    if err.code == "AI_KEY_INVALID":
                        await self._tracker.mark_disabled(
                            base_slot_id,
                            ttl_seconds=_INVALID_KEY_DISABLE_SECONDS,
                            error_code=err.code,
                        )
                        if model_slot_id != base_slot_id:
                            await self._tracker.mark_disabled(
                                model_slot_id,
                                ttl_seconds=_INVALID_KEY_DISABLE_SECONDS,
                                error_code=err.code,
                            )
                        logger.warning(
                            "Gemini API key slot disabled",
                            extra={
                                "slot_id": base_slot_id,
                                "masked_key": masked,
                                "model": candidate_model,
                                "error_code": err.code,
                            },
                        )
                    elif err.code == "AI_DAILY_QUOTA_EXHAUSTED":
                        ttl = err.retry_after_seconds or self._cooldown_rpd_seconds
                        await self._tracker.mark_cooldown(
                            model_slot_id,
                            ttl_seconds=ttl,
                            error_code=err.code,
                        )
                        logger.warning(
                            "Gemini API key slot entered daily quota cooldown",
                            extra={
                                "slot_id": base_slot_id,
                                "masked_key": masked,
                                "model": candidate_model,
                                "cooldown_seconds": ttl,
                                "error_code": err.code,
                            },
                        )
                    elif err.code == "AI_RATE_LIMITED":
                        ttl = err.retry_after_seconds or self._cooldown_rpm_seconds
                        await self._tracker.mark_cooldown(
                            model_slot_id,
                            ttl_seconds=ttl,
                            error_code=err.code,
                        )
                        logger.warning(
                            "Gemini API key slot entered rate-limit cooldown",
                            extra={
                                "slot_id": base_slot_id,
                                "masked_key": masked,
                                "model": candidate_model,
                                "cooldown_seconds": ttl,
                                "error_code": err.code,
                            },
                        )
                    else:
                        ttl = err.retry_after_seconds or _DEFAULT_TRANSIENT_COOLDOWN_SECONDS
                        await self._tracker.mark_cooldown(
                            model_slot_id,
                            ttl_seconds=ttl,
                            error_code=err.code,
                        )
                        logger.warning(
                            "Gemini API key slot entered transient cooldown",
                            extra={
                                "slot_id": base_slot_id,
                                "masked_key": masked,
                                "model": candidate_model,
                                "cooldown_seconds": ttl,
                                "error_code": err.code,
                            },
                        )

        raise GeminiProviderError(
            "All configured Gemini API key slots and fallback models are exhausted or in cooldown.",
            code="AI_ALL_QUOTAS_EXHAUSTED",
            status_code=503,
            http_status=503,
            details={
                "models_tried": candidate_models,
                "slot_count": pool_size,
                "last_error_code": last_error_code,
            },
        )


_FALLBACK_TRACKER_LOCK = threading.Lock()
_FALLBACK_TRACKER_CACHE: dict[str, GeminiQuotaTracker] = {}


def get_fallback_quota_tracker(redis_url: str | None) -> GeminiQuotaTracker:
    """Return a process-cached fallback GeminiQuotaTracker keyed by normalized redis_url."""
    cache_key = (redis_url or "").strip() or "__default__"
    with _FALLBACK_TRACKER_LOCK:
        tracker = _FALLBACK_TRACKER_CACHE.get(cache_key)
        if tracker is None:
            tracker = GeminiQuotaTracker(redis_client=None)
            _FALLBACK_TRACKER_CACHE[cache_key] = tracker
        return tracker


def reset_fallback_quota_trackers() -> None:
    """Clear process-level fallback GeminiQuotaTracker cache (primarily for tests)."""
    with _FALLBACK_TRACKER_LOCK:
        _FALLBACK_TRACKER_CACHE.clear()


def build_gemini_client(
    settings: Settings | None = None,
    redis_client: Any | None = None,
    *,
    tracker: GeminiQuotaTracker | None = None,
    client_factory: Callable[..., GeminiClient] | None = None,
) -> QuotaRotatingGeminiClient:
    """Build a QuotaRotatingGeminiClient wired from runtime Settings and optional Redis."""
    resolved_settings = settings or get_settings()
    resolved_tracker = tracker
    if resolved_tracker is None:
        if redis_client is None:
            resolved_tracker = get_fallback_quota_tracker(resolved_settings.redis_url)
        elif hasattr(redis_client, "redis_url"):
            fallback_tracker = get_fallback_quota_tracker(
                str(getattr(redis_client, "redis_url") or resolved_settings.redis_url)
            )
            resolved_tracker = GeminiQuotaTracker(
                redis_client=redis_client,
                fallback_state=fallback_tracker._fallback_state,
            )
        else:
            resolved_tracker = GeminiQuotaTracker(redis_client=redis_client)

    return QuotaRotatingGeminiClient(
        settings=resolved_settings,
        tracker=resolved_tracker,
        client_factory=client_factory,
    )
