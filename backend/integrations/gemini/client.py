"""Gemini AI provider protocol, Google GenAI SDK adapter, and deterministic mock double."""

from __future__ import annotations

import asyncio
import json
import math
import re
import threading
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Protocol, runtime_checkable

from backend.core.config import Settings, get_settings
from backend.core.errors import AppError, PolicyViolationError
from backend.core.logging import REDACTED, get_logger
from backend.integrations.gemini.prompt_guard import (
    assert_no_secrets_in_payload,
    redact_provider_error,
)
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

logger = get_logger(__name__)

_SDK_CLIENT_CACHE_LOCK = threading.Lock()
_SDK_CLIENT_CACHE: dict[tuple[str, int], Any] = {}

_MARKDOWN_JSON_FENCE_RE = re.compile(
    r"^\s*```(?:json)?\s*(.*?)\s*```\s*$",
    re.DOTALL | re.IGNORECASE,
)


class GeminiProviderError(AppError):
    """Raised when the Gemini provider fails, times out, or returns invalid output."""

    status_code = 502
    code = "AI_PROVIDER_ERROR"
    default_message = "Gemini AI provider request failed."

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
        http_status: int | None = None,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(
            message,
            code=code,
            status_code=status_code,
            details=details,
        )
        self.http_status = http_status
        self.retry_after_seconds = retry_after_seconds
        if http_status is not None:
            self.details.setdefault("http_status", http_status)
        if retry_after_seconds is not None:
            self.details.setdefault("retry_after_seconds", retry_after_seconds)


_STATUS_CODES = r"(400|401|403|404|413|429|500|502|503|504)"
_HTTP_STATUS_RE = re.compile(
    rf"(?i)(?:"
    rf"(?:^|[\s,{{\(\['\"])(?:http(?:/\d+(?:\.\d+)?)?\s+|status(?:_code)?\s*[:=\s]+|code['\"]?\s*[:=]\s*){_STATUS_CODES}\b"
    rf"|\b{_STATUS_CODES}\s+(?:BAD[\s_]+REQUEST|INVALID[\s_]+ARGUMENT|UNAUTHORIZED|UNAUTHENTICATED|FORBIDDEN|PERMISSION[\s_]+DENIED|NOT[\s_]+FOUND|PAYLOAD[\s_]+TOO[\s_]+LARGE|TOO[\s_]+MANY[\s_]+REQUESTS|RESOURCE[\s_]+EXHAUSTED|INTERNAL(?:[\s_]+SERVER[\s_]+ERROR)?|BAD[\s_]+GATEWAY|UNAVAILABLE|SERVICE[\s_]+UNAVAILABLE|DEADLINE[\s_]+EXCEEDED|GATEWAY[\s_]+TIMEOUT)\b"
    rf")"
)
_RETRY_AFTER_TEXT_RE = re.compile(
    r"(?i)(?:retry[-_\s]*(?:after|in)\s*[:=]?\s*|retryDelay['\"]?\s*[:=]\s*['\"]?)(\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds)?\b"
)
_DAILY_QUOTA_RE = re.compile(
    r"(?i)\b(?:daily|per[\s_-]*day|rpd|requests_per_day|tokens_per_day|generate_requests_per_day)\b"
)


def _find_retry_delay_in_obj(obj: Any, *, _depth: int = 0) -> int | None:
    if _depth > 6 or obj is None:
        return None
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            key_lower = str(k).strip().lower()
            if key_lower in {"retrydelay", "retry_delay", "retry_after", "retry_after_seconds"}:
                if isinstance(v, (int, float)) and v > 0:
                    return max(1, int(math.ceil(float(v))))
                if isinstance(v, str):
                    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*s?\s*$", v, re.IGNORECASE)
                    if m:
                        return max(1, int(math.ceil(float(m.group(1)))))
            nested = _find_retry_delay_in_obj(v, _depth=_depth + 1)
            if nested is not None:
                return nested
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            nested = _find_retry_delay_in_obj(item, _depth=_depth + 1)
            if nested is not None:
                return nested
    return None


def _extract_http_status(exc: Exception, safe_msg: str) -> int | None:
    for attr in ("http_status", "status_code", "code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int) and 100 <= val <= 599:
            return val
    resp = getattr(exc, "response", None)
    resp_status = getattr(resp, "status_code", None)
    if isinstance(resp_status, int) and 100 <= resp_status <= 599:
        return resp_status
    match = _HTTP_STATUS_RE.search(safe_msg)
    if match:
        for group_val in match.groups():
            if group_val is not None:
                return int(group_val)
    return None


def _extract_retry_after_seconds(exc: Exception, safe_msg: str) -> int | None:
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None)
    if isinstance(headers, Mapping):
        raw_header = headers.get("Retry-After") or headers.get("retry-after")
        if raw_header is not None:
            try:
                parsed = float(str(raw_header).strip())
                if parsed > 0:
                    return max(1, int(math.ceil(parsed)))
            except ValueError:
                pass
    details_delay = _find_retry_delay_in_obj(getattr(exc, "details", None))
    if details_delay is not None:
        return details_delay
    match = _RETRY_AFTER_TEXT_RE.search(safe_msg)
    if match:
        try:
            parsed = float(match.group(1))
            if parsed > 0:
                return max(1, int(math.ceil(parsed)))
        except ValueError:
            pass
    return None


def _sanitize_error_text(
    text: str,
    *,
    settings: Settings | None = None,
    api_key: str | None = None,
) -> str:
    cleaned = redact_provider_error(text, settings=settings)
    if api_key and api_key.strip():
        cleaned = cleaned.replace(api_key.strip(), REDACTED)
    return cleaned


def classify_gemini_exception(
    exc: Exception,
    *,
    settings: Settings | None = None,
    model: str | None = None,
    latency_ms: int | None = None,
    api_key: str | None = None,
) -> GeminiProviderError:
    """Classify a raw Gemini SDK or transport exception into a structured GeminiProviderError."""
    if isinstance(exc, GeminiProviderError):
        return exc

    safe_msg = _sanitize_error_text(str(exc), settings=settings, api_key=api_key)
    base_details: dict[str, Any] = {}
    if model is not None:
        base_details["model"] = model
    if latency_ms is not None:
        base_details["latency_ms"] = latency_ms

    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return GeminiProviderError(
            f"Gemini request timed out: {safe_msg}" if safe_msg else "Gemini request timed out.",
            code="AI_PROVIDER_TIMEOUT",
            status_code=504,
            http_status=504,
            details=base_details,
        )

    http_status = _extract_http_status(exc, safe_msg)
    retry_after = _extract_retry_after_seconds(exc, safe_msg)
    provider_status = str(getattr(exc, "status", "") or "").upper()
    raw_details_text = _sanitize_error_text(
        str(getattr(exc, "details", "") or ""),
        settings=settings,
        api_key=api_key,
    )
    combined_upper = f"{provider_status} {safe_msg} {raw_details_text}".upper()

    if (
        http_status in (401, 403)
        or (
            http_status not in (429, 500, 502, 503, 504)
            and (
                "API_KEY_INVALID" in combined_upper
                or "API KEY NOT VALID" in combined_upper
                or "INVALID API KEY" in combined_upper
                or "PERMISSION_DENIED" in combined_upper
                or "UNAUTHENTICATED" in combined_upper
            )
        )
    ):
        resolved_http = http_status or 401
        return GeminiProviderError(
            f"Gemini authentication/permission error: {safe_msg}",
            code="AI_KEY_INVALID",
            status_code=401,
            http_status=resolved_http,
            details=base_details,
        )

    if (
        http_status in (400, 413)
        or (
            http_status not in (429, 500, 502, 503, 504)
            and (
                "INVALID_ARGUMENT" in combined_upper
                or "PAYLOAD TOO LARGE" in combined_upper
                or "REQUEST ENTITY TOO LARGE" in combined_upper
            )
        )
    ):
        resolved_http = http_status or 400
        return GeminiProviderError(
            f"Gemini bad request: {safe_msg}",
            code="AI_BAD_REQUEST",
            status_code=400,
            http_status=resolved_http,
            details=base_details,
        )

    if (
        http_status == 404
        or (
            http_status not in (429, 500, 502, 503, 504)
            and (
                "NOT_FOUND" in combined_upper
                or "NOT FOUND" in combined_upper
            )
        )
    ):
        resolved_http = http_status or 404
        return GeminiProviderError(
            f"Gemini model not found: {safe_msg}",
            code="AI_MODEL_NOT_FOUND",
            status_code=404,
            http_status=resolved_http,
            details=base_details,
        )

    if (
        http_status == 429
        or "RESOURCE_EXHAUSTED" in combined_upper
        or "RATE LIMIT" in combined_upper
        or "RATE_LIMIT" in combined_upper
        or "TOO MANY REQUESTS" in combined_upper
        or "QUOTA" in combined_upper
    ):
        is_daily = bool(_DAILY_QUOTA_RE.search(combined_upper))
        err_code = "AI_DAILY_QUOTA_EXHAUSTED" if is_daily else "AI_RATE_LIMITED"
        resolved_http = http_status or 429
        return GeminiProviderError(
            f"Gemini quota exhausted: {safe_msg}",
            code=err_code,
            status_code=429,
            http_status=resolved_http,
            retry_after_seconds=retry_after,
            details=base_details,
        )

    if (
        http_status == 504
        or "DEADLINE_EXCEEDED" in combined_upper
        or "TIMED OUT" in combined_upper
        or "TIMEOUT" in combined_upper
    ):
        resolved_http = http_status or 504
        return GeminiProviderError(
            f"Gemini request timed out: {safe_msg}",
            code="AI_PROVIDER_TIMEOUT",
            status_code=504,
            http_status=resolved_http,
            retry_after_seconds=retry_after,
            details=base_details,
        )

    if (
        http_status in (500, 502, 503)
        or "UNAVAILABLE" in combined_upper
        or "OVERLOADED" in combined_upper
        or "INTERNAL" in provider_status
    ):
        resolved_http = http_status or 503
        return GeminiProviderError(
            f"Gemini transient provider error: {safe_msg}",
            code="AI_PROVIDER_TRANSIENT",
            status_code=503,
            http_status=resolved_http,
            retry_after_seconds=retry_after,
            details=base_details,
        )

    return GeminiProviderError(
        f"Gemini request failed: {safe_msg}",
        code="AI_PROVIDER_ERROR",
        status_code=502,
        http_status=http_status,
        retry_after_seconds=retry_after,
        details=base_details,
    )


class TokenUsage(BaseModel):
    """Token accounting returned by the AI provider."""

    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)


class GeminiRequest(BaseModel):
    """Normalized request envelope passed to a GeminiClient implementation."""

    system_instruction: str
    user_content: str
    response_schema: dict[str, Any] | type[BaseModel] | None = None
    response_mime_type: str = "application/json"
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_output_tokens: int | None = Field(default=None, ge=1)
    timeout_seconds: float | None = Field(default=None, gt=0.0)
    model: str | None = None


class GeminiResponse(BaseModel):
    """Normalized structured response with provider request ID, usage, and latency."""

    text: str
    parsed_json: dict[str, Any] | list[Any] | None = None
    provider: str = "gemini"
    model: str
    provider_request_id: str | None = None
    token_usage: TokenUsage = Field(default_factory=TokenUsage)
    latency_ms: int = Field(default=0, ge=0)


@runtime_checkable
class GeminiClient(Protocol):
    """Protocol implemented by both production GoogleGenAIClient and test doubles."""

    provider_name: str
    model_name: str

    async def generate_structured(self, request: GeminiRequest) -> GeminiResponse:
        """Execute a structured generation call with isolated system/user prompts."""
        ...


def parse_json_payload(raw_text: str) -> dict[str, Any] | list[Any] | None:
    """Parse JSON text safely, stripping optional markdown code fences."""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        return None
    fence_match = _MARKDOWN_JSON_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    parsed = json.loads(cleaned)
    if isinstance(parsed, (dict, list)):
        return parsed
    raise ValueError(f"Expected JSON object or array, got {type(parsed).__name__}.")


class GoogleGenAIClient:
    """Production Gemini client backed by the official google-genai SDK."""

    provider_name: str = "gemini"

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout_seconds: float = 60.0,
        sdk_client: Any | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._api_key = api_key if api_key is not None else self._settings.gemini_api_key
        self.model_name = model or self._settings.gemini_model
        self.timeout_seconds = max(1.0, float(timeout_seconds))
        self._sdk_client = sdk_client

    def _get_or_create_sdk_client(self, effective_timeout_seconds: float) -> Any:
        if self._sdk_client is not None:
            return self._sdk_client
        cleaned_key = (self._api_key or "").strip()
        if not cleaned_key or cleaned_key.lower().startswith("replace_with_"):
            raise GeminiProviderError(
                "GEMINI_API_KEY is not configured.",
                code="AI_CONFIG_ERROR",
                status_code=503,
            )
        timeout_ms = max(1000, int(round(effective_timeout_seconds * 1000)))
        cache_key = (cleaned_key, timeout_ms)
        with _SDK_CLIENT_CACHE_LOCK:
            cached = _SDK_CLIENT_CACHE.get(cache_key)
            if cached is None:
                cached = genai.Client(
                    api_key=cleaned_key,
                    http_options=types.HttpOptions(timeout=timeout_ms),
                )
                _SDK_CLIENT_CACHE[cache_key] = cached
            return cached

    async def aclose(self) -> None:
        """Close an explicitly injected SDK client (shared cached clients close via aclose_cached_sdk_clients)."""
        if self._sdk_client is not None:
            sdk_client = self._sdk_client
            self._sdk_client = None
            aio = getattr(sdk_client, "aio", None)
            aio_aclose = getattr(aio, "aclose", None)
            if callable(aio_aclose):
                await aio_aclose()
            else:
                close_fn = getattr(sdk_client, "close", None)
                if callable(close_fn):
                    close_fn()

    def _build_generate_config(self, request: GeminiRequest) -> types.GenerateContentConfig:
        config_kwargs: dict[str, Any] = {
            "system_instruction": request.system_instruction,
            "temperature": request.temperature,
            "response_mime_type": request.response_mime_type,
        }
        if request.max_output_tokens is not None:
            config_kwargs["max_output_tokens"] = request.max_output_tokens
        if request.response_schema is not None:
            if isinstance(request.response_schema, dict):
                config_kwargs["response_json_schema"] = request.response_schema
            else:
                config_kwargs["response_schema"] = request.response_schema
        return types.GenerateContentConfig(**config_kwargs)

    async def generate_structured(self, request: GeminiRequest) -> GeminiResponse:
        assert_no_secrets_in_payload(request.system_instruction, settings=self._settings)
        assert_no_secrets_in_payload(request.user_content, settings=self._settings)

        effective_model = request.model or self.model_name
        effective_timeout = request.timeout_seconds or self.timeout_seconds
        config = self._build_generate_config(request)

        started = time.perf_counter()
        try:
            sdk_client = self._get_or_create_sdk_client(effective_timeout)
            raw_response = await asyncio.wait_for(
                sdk_client.aio.models.generate_content(
                    model=effective_model,
                    contents=request.user_content,
                    config=config,
                ),
                timeout=effective_timeout,
            )
        except TimeoutError as exc:
            elapsed_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
            logger.warning(
                "Gemini request timed out",
                extra={"model": effective_model, "latency_ms": elapsed_ms},
            )
            raise GeminiProviderError(
                f"Gemini request timed out after {effective_timeout:.1f}s.",
                code="AI_PROVIDER_TIMEOUT",
                status_code=504,
                http_status=504,
                details={"model": effective_model, "latency_ms": elapsed_ms},
            ) from exc
        except PolicyViolationError:
            raise
        except GeminiProviderError:
            raise
        except Exception as exc:
            elapsed_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
            classified = classify_gemini_exception(
                exc,
                settings=self._settings,
                model=effective_model,
                latency_ms=elapsed_ms,
                api_key=self._api_key,
            )
            logger.warning(
                "Gemini request failed",
                extra={
                    "model": effective_model,
                    "latency_ms": elapsed_ms,
                    "error_code": classified.code,
                    "http_status": classified.http_status,
                    "error": classified.message,
                },
            )
            raise classified from exc

        latency_ms = max(0, int(round((time.perf_counter() - started) * 1000)))

        raw_text = getattr(raw_response, "text", None) or ""
        parsed_obj = getattr(raw_response, "parsed", None)
        parsed_json: dict[str, Any] | list[Any] | None = None

        if isinstance(parsed_obj, BaseModel):
            parsed_json = parsed_obj.model_dump(mode="json")
            if not raw_text:
                raw_text = parsed_obj.model_dump_json()
        elif isinstance(parsed_obj, (dict, list)):
            parsed_json = parsed_obj
            if not raw_text:
                raw_text = json.dumps(parsed_obj, ensure_ascii=False)
        elif request.response_mime_type == "application/json" and raw_text.strip():
            try:
                parsed_json = parse_json_payload(raw_text)
            except Exception as exc:
                raise GeminiProviderError(
                    f"Gemini returned invalid JSON payload: {exc}",
                    code="AI_INVALID_JSON",
                    details={"model": effective_model, "latency_ms": latency_ms},
                ) from exc

        usage_meta = getattr(raw_response, "usage_metadata", None)
        input_tokens = int(getattr(usage_meta, "prompt_token_count", 0) or 0)
        output_tokens = int(getattr(usage_meta, "candidates_token_count", 0) or 0)
        total_tokens = int(
            getattr(usage_meta, "total_token_count", 0) or (input_tokens + output_tokens)
        )
        provider_request_id = getattr(raw_response, "response_id", None)

        return GeminiResponse(
            text=raw_text,
            parsed_json=parsed_json,
            provider=self.provider_name,
            model=effective_model,
            provider_request_id=str(provider_request_id) if provider_request_id else None,
            token_usage=TokenUsage(
                input_tokens=max(0, input_tokens),
                output_tokens=max(0, output_tokens),
                total_tokens=max(0, total_tokens),
            ),
            latency_ms=latency_ms,
        )


async def aclose_cached_sdk_clients() -> None:
    """Close and clear all process-cached Google GenAI SDK clients."""
    with _SDK_CLIENT_CACHE_LOCK:
        clients = list(_SDK_CLIENT_CACHE.values())
        _SDK_CLIENT_CACHE.clear()

    for client in clients:
        try:
            aio = getattr(client, "aio", None)
            aio_aclose = getattr(aio, "aclose", None)
            if callable(aio_aclose):
                await aio_aclose()
            else:
                close_fn = getattr(client, "close", None)
                if callable(close_fn):
                    close_fn()
        except Exception as exc:
            logger.warning(
                "Failed to close cached Gemini SDK client cleanly",
                extra={"error_type": type(exc).__name__},
            )


MockHandlerReturn = GeminiResponse | dict[str, Any] | list[Any] | str | Exception
MockHandler = Callable[[GeminiRequest], MockHandlerReturn | Awaitable[MockHandlerReturn]]


class MockGeminiClient:
    """Deterministic injectable GeminiClient test double for contract and integration tests."""

    def __init__(
        self,
        *,
        responses: Sequence[MockHandlerReturn] | None = None,
        handler: MockHandler | None = None,
        provider_name: str = "gemini",
        model_name: str = "gemini-3.5-flash-lite",
        default_input_tokens: int = 120,
        default_output_tokens: int = 80,
        default_latency_ms: int = 15,
    ) -> None:
        self.provider_name = provider_name
        self.model_name = model_name
        self._queue: deque[MockHandlerReturn] = deque(responses or [])
        self._handler = handler
        self._default_input_tokens = default_input_tokens
        self._default_output_tokens = default_output_tokens
        self._default_latency_ms = default_latency_ms
        self.requests: list[GeminiRequest] = []

    def enqueue(self, item: MockHandlerReturn) -> None:
        """Append a canned response or exception to the FIFO mock queue."""
        self._queue.append(item)

    async def generate_structured(self, request: GeminiRequest) -> GeminiResponse:
        assert_no_secrets_in_payload(request.system_instruction)
        assert_no_secrets_in_payload(request.user_content)
        self.requests.append(request)

        outcome: MockHandlerReturn
        if self._handler is not None:
            result = self._handler(request)
            if asyncio.iscoroutine(result) or isinstance(result, Awaitable):
                outcome = await result  # type: ignore[misc]
            else:
                outcome = result
        elif self._queue:
            outcome = self._queue.popleft()
        else:
            raise GeminiProviderError(
                "MockGeminiClient has no queued responses or handler.",
                code="AI_MOCK_EXHAUSTED",
            )

        if isinstance(outcome, Exception):
            raise outcome

        if isinstance(outcome, GeminiResponse):
            return outcome

        model_used = request.model or self.model_name
        request_id = f"mock-req-{uuid.uuid5(uuid.NAMESPACE_OID, str(len(self.requests)))}"

        if isinstance(outcome, (dict, list)):
            text = json.dumps(outcome, ensure_ascii=False)
            return GeminiResponse(
                text=text,
                parsed_json=outcome,
                provider=self.provider_name,
                model=model_used,
                provider_request_id=request_id,
                token_usage=TokenUsage(
                    input_tokens=self._default_input_tokens,
                    output_tokens=self._default_output_tokens,
                    total_tokens=self._default_input_tokens + self._default_output_tokens,
                ),
                latency_ms=self._default_latency_ms,
            )

        if isinstance(outcome, str):
            parsed: dict[str, Any] | list[Any] | None = None
            if request.response_mime_type == "application/json":
                try:
                    parsed = parse_json_payload(outcome)
                except Exception as exc:
                    raise GeminiProviderError(
                        f"Mock Gemini returned invalid JSON payload: {exc}",
                        code="AI_INVALID_JSON",
                    ) from exc
            return GeminiResponse(
                text=outcome,
                parsed_json=parsed,
                provider=self.provider_name,
                model=model_used,
                provider_request_id=request_id,
                token_usage=TokenUsage(
                    input_tokens=self._default_input_tokens,
                    output_tokens=self._default_output_tokens,
                    total_tokens=self._default_input_tokens + self._default_output_tokens,
                ),
                latency_ms=self._default_latency_ms,
            )

        raise TypeError(f"Unsupported mock outcome type: {type(outcome).__name__}")
