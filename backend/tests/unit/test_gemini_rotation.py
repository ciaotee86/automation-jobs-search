"""Unit and API integration tests for Multi-Key Gemini Pool Rotation (Option 1)."""

from __future__ import annotations

import io
import json
import logging
import time
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.apps.api.main import create_app
from backend.apps.api.routes import settings as settings_routes
from backend.apps.worker import main as worker_main
from backend.core.config import Settings, get_settings, reset_settings_cache
from backend.core.logging import (
    REDACTED,
    JsonLogFormatter,
    SecretRedactionFilter,
    bind_log_context,
    clear_log_context,
)
from backend.integrations.gemini.client import (
    GeminiProviderError,
    GeminiRequest,
    GeminiResponse,
    TokenUsage,
    classify_gemini_exception,
)
from backend.integrations.gemini.pool import (
    GeminiQuotaTracker,
    QuotaRotatingGeminiClient,
    mask_api_key,
)
from backend.tests.conftest import (
    TEST_AUTH_SECRET_KEY,
    TEST_DATABASE_URL,
    TEST_OPERATOR_PASSWORD,
    TEST_OPERATOR_PASSWORD_HASH,
    TEST_OPERATOR_USERNAME,
    TEST_TOKEN_ENCRYPTION_KEY,
)


class _StubHttpResponse:
    def __init__(self, status_code: int, headers: dict[str, str] | None = None) -> None:
        self.status_code = status_code
        self.headers = headers or {}


class _StubSdkException(Exception):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        http_status: int | None = None,
        status: str | None = None,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        if status_code is not None:
            self.status_code = status_code
        if http_status is not None:
            self.http_status = http_status
        if status is not None:
            self.status = status
        if details is not None:
            self.details = details
        if status_code is not None or headers is not None:
            self.response = _StubHttpResponse(
                status_code=http_status or status_code or 500,
                headers=headers,
            )


class _FakeRedisClient:
    def __init__(self, initial: dict[str, str] | None = None, *, fail: bool = False) -> None:
        self.store: dict[str, str] = dict(initial or {})
        self.ttls: dict[str, int] = {}
        self.counters: dict[str, int] = {}
        self.fail = fail

    async def get(self, key: str) -> str | None:
        if self.fail:
            raise ConnectionError("Redis unreachable")
        return self.store.get(key)

    async def set(self, key: str, value: str, *, ex: int | None = None, nx: bool = False) -> bool:
        if self.fail:
            raise ConnectionError("Redis unreachable")
        if nx and key in self.store:
            return False
        self.store[key] = value
        if ex is not None:
            self.ttls[key] = ex
        return True

    async def incr(self, key: str) -> int:
        if self.fail:
            raise ConnectionError("Redis unreachable")
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key]

    async def close(self) -> None:
        return None


def _make_request(model: str | None = None) -> GeminiRequest:
    return GeminiRequest(
        system_instruction="Return strict JSON.",
        user_content="Analyze remote Python contract job.",
        model=model,
    )


def _make_response(model: str, marker: str = "ok") -> GeminiResponse:
    return GeminiResponse(
        text=json.dumps({"status": marker}),
        parsed_json={"status": marker},
        provider="gemini",
        model=model,
        provider_request_id=f"req-{marker}",
        token_usage=TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15),
        latency_ms=12,
    )


class TestGeminiPoolSettingsParsing:
    """Verify GEMINI_API_KEYS parsing, single-key fallback, and secret redaction."""

    def test_comma_separated_gemini_api_keys_deduplicates_preserving_order(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv(
            "GEMINI_API_KEYS",
            " AIzaSyPoolKeyOne00001111 , AIzaSyPoolKeyTwo00002222, "
            "AIzaSyPoolKeyOne00001111 , , AIzaSyPoolKeyThree00003333 ",
        )
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)

        cfg = Settings(_env_file=None)

        assert cfg.gemini_api_keys == [
            "AIzaSyPoolKeyOne00001111",
            "AIzaSyPoolKeyTwo00002222",
            "AIzaSyPoolKeyThree00003333",
        ]
        assert cfg.get_gemini_api_keys() == [
            "AIzaSyPoolKeyOne00001111",
            "AIzaSyPoolKeyTwo00002222",
            "AIzaSyPoolKeyThree00003333",
        ]

    def test_json_array_gemini_api_keys_parses_and_deduplicates(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv(
            "GEMINI_API_KEYS",
            '["AIzaSyJsonKeyAlpha1111", "AIzaSyJsonKeyBeta2222", "AIzaSyJsonKeyAlpha1111", ""]',
        )
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)

        cfg = Settings(_env_file=None)

        assert cfg.gemini_api_keys == [
            "AIzaSyJsonKeyAlpha1111",
            "AIzaSyJsonKeyBeta2222",
        ]
        assert cfg.get_gemini_api_keys() == [
            "AIzaSyJsonKeyAlpha1111",
            "AIzaSyJsonKeyBeta2222",
        ]

    def test_fallback_to_single_gemini_api_key_when_pool_absent_or_placeholder(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("GEMINI_API_KEYS", "")
        monkeypatch.setenv("GEMINI_API_KEY", "AIzaSySingleFallbackKey9999")
        cfg_empty_pool = Settings(_env_file=None)
        assert cfg_empty_pool.get_gemini_api_keys() == ["AIzaSySingleFallbackKey9999"]

        monkeypatch.setenv("GEMINI_API_KEYS", "replace_with_pool_key")
        cfg_placeholder_pool = Settings(_env_file=None)
        assert cfg_placeholder_pool.get_gemini_api_keys() == ["AIzaSySingleFallbackKey9999"]

        monkeypatch.setenv("GEMINI_API_KEYS", "replace_with_pool_key")
        monkeypatch.setenv("GEMINI_API_KEY", "replace_with_single_key")
        cfg_unconfigured = Settings(_env_file=None)
        assert cfg_unconfigured.get_gemini_api_keys() == []

    def test_iter_secret_values_and_secret_redaction_filter_cover_all_pool_keys(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        key_single = "PoolSecretSingle0000"  # noqa: S105
        key_1 = "PoolSecretAlpha1111"  # noqa: S105
        key_2 = "PoolSecretBeta2222"  # noqa: S105
        key_3 = "PoolSecretGamma3333"  # noqa: S105

        monkeypatch.setenv("GEMINI_API_KEY", key_single)
        monkeypatch.setenv("GEMINI_API_KEYS", f"{key_1},{key_2},{key_3}")
        reset_settings_cache()

        secrets = get_settings().iter_secret_values()
        for expected_secret in (key_single, key_1, key_2, key_3):
            assert expected_secret in secrets

        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(JsonLogFormatter(default_service="worker"))
        handler.addFilter(SecretRedactionFilter())

        test_logger = logging.getLogger("test.gemini.pool.redaction")
        test_logger.handlers.clear()
        test_logger.propagate = False
        test_logger.setLevel(logging.INFO)
        test_logger.addHandler(handler)

        tokens = bind_log_context(correlation_id="corr-pool-redact-1", service="worker")
        try:
            test_logger.warning(
                f"Pool keys leaked: {key_single} | {key_1} | {key_2} | {key_3}",
                extra={
                    "pool_dump": [key_1, key_2, key_3],
                    "nested": {"fallback": key_single},
                },
            )
        finally:
            clear_log_context(tokens)

        raw_log = stream.getvalue().strip()
        parsed = json.loads(raw_log)
        for expected_secret in (key_single, key_1, key_2, key_3):
            assert expected_secret not in raw_log

        assert parsed["message"] == (
            f"Pool keys leaked: {REDACTED} | {REDACTED} | {REDACTED} | {REDACTED}"
        )
        assert parsed["extra"]["pool_dump"] == [REDACTED, REDACTED, REDACTED]
        assert parsed["extra"]["nested"]["fallback"] == REDACTED


class TestClassifyGeminiException:
    """Verify Gemini SDK/HTTP exception classification and retry_after parsing."""

    def test_429_rpm_maps_to_ai_rate_limited_and_parses_retry_after(self) -> None:
        exc_details = _StubSdkException(
            "429 RESOURCE_EXHAUSTED: Rate limit exceeded",
            http_status=429,
            status="RESOURCE_EXHAUSTED",
            details={"retryInfo": {"retryDelay": "17s"}},
        )
        err_details = classify_gemini_exception(exc_details, model="gemini-2.5-flash")
        assert err_details.code == "AI_RATE_LIMITED"
        assert err_details.status_code == 429
        assert err_details.http_status == 429
        assert err_details.retry_after_seconds == 17

        exc_header = _StubSdkException(
            "Too many requests",
            status_code=429,
            headers={"Retry-After": "42"},
        )
        err_header = classify_gemini_exception(exc_header, model="gemini-2.5-flash")
        assert err_header.code == "AI_RATE_LIMITED"
        assert err_header.retry_after_seconds == 42

        exc_text = RuntimeError("HTTP 429 Too Many Requests; retry after 12.5s")
        err_text = classify_gemini_exception(exc_text, model="gemini-2.5-flash")
        assert err_text.code == "AI_RATE_LIMITED"
        assert err_text.retry_after_seconds == 13

    def test_429_daily_rpd_maps_to_ai_daily_quota_exhausted(self) -> None:
        exc = _StubSdkException(
            "429 RESOURCE_EXHAUSTED: Quota exceeded for metric generate_requests_per_day, retry in 3600s",
            status_code=429,
            status="RESOURCE_EXHAUSTED",
        )
        err = classify_gemini_exception(exc, model="gemini-2.5-flash")

        assert err.code == "AI_DAILY_QUOTA_EXHAUSTED"
        assert err.status_code == 429
        assert err.http_status == 429
        assert err.retry_after_seconds == 3600

    @pytest.mark.parametrize(
        ("http_code", "provider_status", "msg"),
        [
            (401, "UNAUTHENTICATED", "Request had invalid authentication credentials."),
            (403, "PERMISSION_DENIED", "API_KEY_INVALID: API key not valid."),
        ],
    )
    def test_401_and_403_map_to_ai_key_invalid(
        self,
        http_code: int,
        provider_status: str,
        msg: str,
    ) -> None:
        exc = _StubSdkException(msg, status_code=http_code, status=provider_status)
        err = classify_gemini_exception(
            exc,
            model="gemini-2.5-flash",
            api_key="PoolKeyShouldBeScrubbed9999",
        )

        assert err.code == "AI_KEY_INVALID"
        assert err.status_code == 401
        assert err.http_status == http_code

    def test_400_maps_to_ai_bad_request(self) -> None:
        exc = _StubSdkException(
            "400 INVALID_ARGUMENT: response_json_schema is invalid",
            status_code=400,
            status="INVALID_ARGUMENT",
        )
        err = classify_gemini_exception(exc, model="gemini-2.5-flash")

        assert err.code == "AI_BAD_REQUEST"
        assert err.status_code == 400
        assert err.http_status == 400

    def test_504_and_timeout_map_to_ai_provider_timeout(self) -> None:
        err_native = classify_gemini_exception(
            TimeoutError("upstream socket timed out"),
            model="gemini-2.5-flash",
        )
        assert err_native.code == "AI_PROVIDER_TIMEOUT"
        assert err_native.status_code == 504
        assert err_native.http_status == 504

        exc_http_504 = _StubSdkException(
            "504 DEADLINE_EXCEEDED",
            status_code=504,
            status="DEADLINE_EXCEEDED",
        )
        err_http = classify_gemini_exception(exc_http_504, model="gemini-2.5-flash")
        assert err_http.code == "AI_PROVIDER_TIMEOUT"
        assert err_http.status_code == 504
        assert err_http.http_status == 504

    def test_classify_redacts_api_key_from_error_message(self) -> None:
        leaked_key = "SecretGeminiKeyInException8888"  # noqa: S105
        exc = _StubSdkException(
            f"403 PERMISSION_DENIED for key {leaked_key}",
            status_code=403,
        )
        err = classify_gemini_exception(exc, api_key=leaked_key)

        assert leaked_key not in err.message
        assert REDACTED in err.message


class TestQuotaRotatingGeminiClient:
    """Verify sticky/round_robin rotation, error handling, fallback models, and masking."""

    async def test_sticky_stays_on_slot1_until_429_then_rotates_to_slot2_and_stamps_model(
        self,
    ) -> None:
        key_1 = "AIzaSyStickyAlpha00001111"
        key_2 = "AIzaSyStickyBeta00002222"
        calls: list[tuple[str, str]] = []
        fail_key1 = {"active": False}

        class _FakeInner:
            def __init__(self, *, api_key: str, model: str) -> None:
                self.api_key = api_key
                self.model = model

            async def generate_structured(self, request: GeminiRequest) -> GeminiResponse:
                calls.append((self.api_key, request.model or self.model))
                if self.api_key == key_1 and fail_key1["active"]:
                    raise _StubSdkException(
                        "429 RESOURCE_EXHAUSTED: RPM limit reached",
                        status_code=429,
                        headers={"Retry-After": "20"},
                    )
                # Return mismatched inner model name to assert pool stamps candidate model.
                return _make_response("inner-stale-name", marker=self.api_key[-4:])

        client = QuotaRotatingGeminiClient(
            settings=Settings(_env_file=None),
            api_keys=[key_1, key_2],
            model="gemini-2.5-flash",
            rotation_strategy="sticky",
            client_factory=lambda api_key, model: _FakeInner(api_key=api_key, model=model),
        )

        res1 = await client.generate_structured(_make_request())
        res2 = await client.generate_structured(_make_request())
        assert res1.model == "gemini-2.5-flash"
        assert res1.parsed_json == {"status": "1111"}
        assert res2.parsed_json == {"status": "1111"}
        assert calls == [
            (key_1, "gemini-2.5-flash"),
            (key_1, "gemini-2.5-flash"),
        ]

        fail_key1["active"] = True
        res3 = await client.generate_structured(_make_request())
        assert res3.model == "gemini-2.5-flash"
        assert res3.parsed_json == {"status": "2222"}
        assert calls == [
            (key_1, "gemini-2.5-flash"),
            (key_1, "gemini-2.5-flash"),
            (key_1, "gemini-2.5-flash"),
            (key_2, "gemini-2.5-flash"),
        ]

        # Subsequent call skips cooling-down gemini#1 completely.
        res4 = await client.generate_structured(_make_request())
        assert res4.parsed_json == {"status": "2222"}
        assert calls[-1] == (key_2, "gemini-2.5-flash")
        assert len(calls) == 5

        pool_status = await client.get_pool_status()
        assert pool_status[0].slot_id == "gemini#1"
        assert pool_status[0].status == "cooldown"
        assert pool_status[0].last_error_code == "AI_RATE_LIMITED"
        assert 1 <= pool_status[0].cooldown_remaining_seconds <= 20
        assert pool_status[1].slot_id == "gemini#2"
        assert pool_status[1].status == "active"

    async def test_round_robin_rotates_evenly_across_active_slots(self) -> None:
        keys = [
            "AIzaSyRoundRobinOne1111",
            "AIzaSyRoundRobinTwo2222",
            "AIzaSyRoundRobinThree3333",
        ]
        used_keys: list[str] = []

        class _FakeInner:
            def __init__(self, *, api_key: str, model: str) -> None:
                self.api_key = api_key
                self.model = model

            async def generate_structured(self, request: GeminiRequest) -> GeminiResponse:
                used_keys.append(self.api_key)
                return _make_response(request.model or self.model, marker=self.api_key[-4:])

        client = QuotaRotatingGeminiClient(
            settings=Settings(_env_file=None),
            api_keys=keys,
            model="gemini-2.5-flash",
            rotation_strategy="round_robin",
            client_factory=lambda api_key, model: _FakeInner(api_key=api_key, model=model),
        )

        for _ in range(6):
            res = await client.generate_structured(_make_request())
            assert res.model == "gemini-2.5-flash"

        assert used_keys == [keys[0], keys[1], keys[2], keys[0], keys[1], keys[2]]
        assert used_keys.count(keys[0]) == 2
        assert used_keys.count(keys[1]) == 2
        assert used_keys.count(keys[2]) == 2

    async def test_bad_request_400_raises_immediately_without_rotating(self) -> None:
        key_1 = "AIzaSyBadReqOne1111"
        key_2 = "AIzaSyBadReqTwo2222"
        calls_by_key: dict[str, int] = {key_1: 0, key_2: 0}

        class _FakeInner:
            def __init__(self, *, api_key: str, model: str) -> None:
                self.api_key = api_key
                self.model = model

            async def generate_structured(self, request: GeminiRequest) -> GeminiResponse:
                calls_by_key[self.api_key] += 1
                if self.api_key == key_1:
                    raise _StubSdkException(
                        "400 INVALID_ARGUMENT: prompt violates schema",
                        status_code=400,
                        status="INVALID_ARGUMENT",
                    )
                return _make_response(request.model or self.model)

        client = QuotaRotatingGeminiClient(
            settings=Settings(_env_file=None),
            api_keys=[key_1, key_2],
            model="gemini-2.5-flash",
            rotation_strategy="sticky",
            client_factory=lambda api_key, model: _FakeInner(api_key=api_key, model=model),
        )

        with pytest.raises(GeminiProviderError) as exc_info:
            await client.generate_structured(_make_request())

        assert exc_info.value.code == "AI_BAD_REQUEST"
        assert exc_info.value.status_code == 400
        assert calls_by_key[key_1] == 1
        assert calls_by_key[key_2] == 0

        pool_status = await client.get_pool_status()
        assert pool_status[0].status == "active"
        assert pool_status[1].status == "active"

    async def test_invalid_key_disables_slot_for_86400s_and_rotates_to_next_slot(
        self,
    ) -> None:
        key_1 = "AIzaSyRevokedKeyOne1111"
        key_2 = "AIzaSyHealthyKeyTwo2222"
        calls_by_key: dict[str, int] = {key_1: 0, key_2: 0}

        class _FakeInner:
            def __init__(self, *, api_key: str, model: str) -> None:
                self.api_key = api_key
                self.model = model

            async def generate_structured(self, request: GeminiRequest) -> GeminiResponse:
                calls_by_key[self.api_key] += 1
                if self.api_key == key_1:
                    raise _StubSdkException(
                        "403 PERMISSION_DENIED: API_KEY_INVALID",
                        status_code=403,
                        status="PERMISSION_DENIED",
                    )
                return _make_response(request.model or self.model, marker="healthy")

        client = QuotaRotatingGeminiClient(
            settings=Settings(_env_file=None),
            api_keys=[key_1, key_2],
            model="gemini-2.5-flash",
            rotation_strategy="sticky",
            client_factory=lambda api_key, model: _FakeInner(api_key=api_key, model=model),
        )

        res1 = await client.generate_structured(_make_request())
        assert res1.parsed_json == {"status": "healthy"}
        assert res1.model == "gemini-2.5-flash"

        pool_status = await client.get_pool_status()
        assert pool_status[0].slot_id == "gemini#1"
        assert pool_status[0].status == "disabled"
        assert pool_status[0].last_error_code == "AI_KEY_INVALID"
        assert 86390 <= pool_status[0].cooldown_remaining_seconds <= 86400
        assert pool_status[1].slot_id == "gemini#2"
        assert pool_status[1].status == "active"

        # Second call bypasses disabled gemini#1 completely.
        res2 = await client.generate_structured(_make_request())
        assert res2.parsed_json == {"status": "healthy"}
        assert calls_by_key[key_1] == 1
        assert calls_by_key[key_2] == 2

    async def test_explicit_fallback_model_activates_only_after_all_primary_slots_cooldown(
        self,
    ) -> None:
        key_1 = "AIzaSyFallbackOne1111"
        key_2 = "AIzaSyFallbackTwo2222"
        calls: list[tuple[str, str]] = []
        fail_key2_primary = {"active": False}

        class _FakeInner:
            def __init__(self, *, api_key: str, model: str) -> None:
                self.api_key = api_key
                self.model = model

            async def generate_structured(self, request: GeminiRequest) -> GeminiResponse:
                model_used = request.model or self.model
                calls.append((self.api_key, model_used))
                if model_used == "gemini-2.5-flash":
                    if self.api_key == key_1:
                        raise _StubSdkException(
                            "429 RESOURCE_EXHAUSTED",
                            status_code=429,
                            headers={"Retry-After": "60"},
                        )
                    if self.api_key == key_2 and fail_key2_primary["active"]:
                        raise _StubSdkException(
                            "429 RESOURCE_EXHAUSTED",
                            status_code=429,
                            headers={"Retry-After": "60"},
                        )
                return _make_response("untrusted-inner-model", marker=model_used)

        client = QuotaRotatingGeminiClient(
            settings=Settings(_env_file=None),
            api_keys=[key_1, key_2],
            model="gemini-2.5-flash",
            fallback_models=["gemini-2.5-flash-lite"],
            rotation_strategy="sticky",
            client_factory=lambda api_key, model: _FakeInner(api_key=api_key, model=model),
        )

        # Key 1 fails on primary, key 2 succeeds on primary -> fallback NOT touched yet.
        res_primary = await client.generate_structured(_make_request())
        assert res_primary.model == "gemini-2.5-flash"
        assert all(m == "gemini-2.5-flash" for _, m in calls)

        # Now key 2 also hits 429 on primary -> all primary slots cooling down -> fallback activates.
        fail_key2_primary["active"] = True
        res_fallback = await client.generate_structured(_make_request())
        assert res_fallback.model == "gemini-2.5-flash-lite"
        assert res_fallback.parsed_json == {"status": "gemini-2.5-flash-lite"}
        assert calls == [
            (key_1, "gemini-2.5-flash"),
            (key_2, "gemini-2.5-flash"),
            (key_2, "gemini-2.5-flash"),
            (key_1, "gemini-2.5-flash-lite"),
        ]

    async def test_all_keys_and_fallback_models_exhausted_raises_ai_all_quotas_exhausted(
        self,
    ) -> None:
        key_1 = "AIzaSyExhaustedOne1111"
        key_2 = "AIzaSyExhaustedTwo2222"
        calls: list[tuple[str, str]] = []

        class _Always429Inner:
            def __init__(self, *, api_key: str, model: str) -> None:
                self.api_key = api_key
                self.model = model

            async def generate_structured(self, request: GeminiRequest) -> GeminiResponse:
                calls.append((self.api_key, request.model or self.model))
                raise _StubSdkException(
                    "429 RESOURCE_EXHAUSTED: RPM limit reached",
                    status_code=429,
                    headers={"Retry-After": "45"},
                )

        client = QuotaRotatingGeminiClient(
            settings=Settings(_env_file=None),
            api_keys=[key_1, key_2],
            model="gemini-2.5-flash",
            fallback_models=["gemini-2.5-flash-lite"],
            rotation_strategy="sticky",
            client_factory=lambda api_key, model: _Always429Inner(api_key=api_key, model=model),
        )

        with pytest.raises(GeminiProviderError) as exc_info:
            await client.generate_structured(_make_request())

        err = exc_info.value
        assert err.code == "AI_ALL_QUOTAS_EXHAUSTED"
        assert err.status_code == 503
        assert err.http_status == 503
        assert err.details["models_tried"] == ["gemini-2.5-flash", "gemini-2.5-flash-lite"]
        assert err.details["slot_count"] == 2
        assert err.details["last_error_code"] == "AI_RATE_LIMITED"
        assert calls == [
            (key_1, "gemini-2.5-flash"),
            (key_2, "gemini-2.5-flash"),
            (key_1, "gemini-2.5-flash-lite"),
            (key_2, "gemini-2.5-flash-lite"),
        ]

    async def test_get_pool_status_returns_masked_keys_with_zero_full_keys_exposed(
        self,
    ) -> None:
        key_1 = "AIzaSyTopSecretPoolAlpha1234"
        key_2 = "AIzaSyTopSecretPoolBeta5678"

        configured_client = QuotaRotatingGeminiClient(
            settings=Settings(_env_file=None),
            api_keys=[key_1, key_2],
            model="gemini-2.5-flash",
        )
        statuses = await configured_client.get_pool_status()
        assert len(statuses) == 2
        assert statuses[0].slot_id == "gemini#1"
        assert statuses[0].masked_key == "...1234"
        assert statuses[0].model == "gemini-2.5-flash"
        assert statuses[0].status == "active"
        assert statuses[1].slot_id == "gemini#2"
        assert statuses[1].masked_key == "...5678"
        assert statuses[1].status == "active"

        serialized = json.dumps([s.model_dump(mode="json") for s in statuses])
        assert key_1 not in serialized
        assert key_2 not in serialized
        assert mask_api_key("abcd") == "..."
        assert mask_api_key("") == ""

        unconfigured_client = QuotaRotatingGeminiClient(
            settings=Settings(_env_file=None),
            api_keys=[],
            model="gemini-2.5-flash",
        )
        unconfigured = await unconfigured_client.get_pool_status()
        assert len(unconfigured) == 1
        assert unconfigured[0].slot_id == "gemini#1"
        assert unconfigured[0].masked_key == ""
        assert unconfigured[0].status == "unconfigured"

    async def test_redis_tracker_and_worker_client_builder_behavior(self) -> None:
        fake_redis = _FakeRedisClient()
        tracker = GeminiQuotaTracker(redis_client=fake_redis)

        await tracker.mark_cooldown("gemini#1", ttl_seconds=30, error_code="AI_RATE_LIMITED")
        assert "ai_pool:slot:gemini#1" in fake_redis.store
        assert fake_redis.ttls["ai_pool:slot:gemini#1"] == 30
        state = await tracker.get_slot_state("gemini#1")
        assert state.status == "cooldown"
        assert state.last_error_code == "AI_RATE_LIMITED"
        assert 1 <= state.cooldown_remaining_seconds <= 30

        assert await tracker.next_rr_index(3) == 0
        assert await tracker.next_rr_index(3) == 1
        assert await tracker.next_rr_index(3) == 2

        failing_redis = _FakeRedisClient(fail=True)
        fallback_tracker = GeminiQuotaTracker(redis_client=failing_redis)
        await fallback_tracker.mark_disabled("gemini#2", ttl_seconds=86400, error_code="AI_KEY_INVALID")
        fallback_state = await fallback_tracker.get_slot_state("gemini#2")
        assert fallback_state.status == "disabled"
        assert 86390 <= fallback_state.cooldown_remaining_seconds <= 86400

        cfg = Settings(
            _env_file=None,
            gemini_api_keys=["AIzaSyWorkerPoolOne1111", "AIzaSyWorkerPoolTwo2222"],
            gemini_rotation_strategy="round_robin",
            gemini_fallback_models=["gemini-2.5-flash-lite"],
        )
        worker_client = worker_main._build_worker_gemini_client(cfg, {"redis_wrapper": fake_redis})
        assert isinstance(worker_client, QuotaRotatingGeminiClient)
        worker_status = await worker_client.get_pool_status()
        assert [s.masked_key for s in worker_status] == ["...1111", "...2222"]


class TestSettingsApiGeminiPoolIntegration:
    """Verify GET /api/v1/settings surfaces gemini_rotation_strategy and masked ai_key_pool."""

    async def test_get_settings_returns_rotation_strategy_and_masked_ai_key_pool(
        self,
        db_engine: AsyncEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        del db_engine
        key_1 = "AIzaSyApiPoolSecretOne1111"
        key_2 = "AIzaSyApiPoolSecretTwo2222"
        key_3 = "AIzaSyApiPoolSecretThree3333"

        custom_settings = Settings(
            _env_file=None,
            app_env="local",
            database_url=TEST_DATABASE_URL,
            redis_url="redis://localhost:6379/15",
            auth_secret_key=TEST_AUTH_SECRET_KEY,
            token_encryption_key=TEST_TOKEN_ENCRYPTION_KEY,
            operator_username=TEST_OPERATOR_USERNAME,
            operator_password_hash=TEST_OPERATOR_PASSWORD_HASH,
            operator_password="",
            outreach_mode="shadow",
            gmail_mcp_allow_send=False,
            outreach_global_pause=True,
            gemini_api_keys=[key_1, key_2, key_3],
            gemini_model="gemini-2.5-flash",
            gemini_rotation_strategy="round_robin",
        )

        cooldown_payload = json.dumps(
            {
                "status": "cooldown",
                "until_ts": time.time() + 45.0,
                "last_error_code": "AI_RATE_LIMITED",
            }
        )
        disabled_payload = json.dumps(
            {
                "status": "disabled",
                "until_ts": time.time() + 86400.0,
                "last_error_code": "AI_KEY_INVALID",
            }
        )
        fake_store = {
            "ai_pool:slot:gemini#2": cooldown_payload,
            "ai_pool:slot:gemini#3": disabled_payload,
        }

        class _FakeSettingsRedisWrapper:
            def __init__(
                self,
                redis_url: str,
                *,
                connect_timeout: float = 0.2,
                socket_timeout: float = 0.2,
            ) -> None:
                del redis_url, connect_timeout, socket_timeout

            async def get(self, key: str) -> str | None:
                return fake_store.get(key)

            async def set(
                self,
                key: str,
                value: str,
                *,
                ex: int | None = None,
                nx: bool = False,
            ) -> bool:
                del ex, nx
                fake_store[key] = value
                return True

            async def close(self) -> None:
                return None

        monkeypatch.setattr(settings_routes, "RedisClientWrapper", _FakeSettingsRedisWrapper)

        fastapi_app = create_app(custom_settings=custom_settings)
        fastapi_app.dependency_overrides[get_settings] = lambda: custom_settings
        try:
            transport = ASGITransport(app=fastapi_app)
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                login_resp = await client.post(
                    "/api/v1/auth/login",
                    json={
                        "username": TEST_OPERATOR_USERNAME,
                        "password": TEST_OPERATOR_PASSWORD,
                    },
                )
                assert login_resp.status_code == 200
                token = login_resp.json()["data"]["access_token"]

                resp = await client.get(
                    "/api/v1/settings",
                    headers={"Authorization": f"Bearer {token}"},
                )

            assert resp.status_code == 200
            raw_body = resp.text
            assert key_1 not in raw_body
            assert key_2 not in raw_body
            assert key_3 not in raw_body

            data = resp.json()["data"]
            assert data["gemini_rotation_strategy"] == "round_robin"
            pool = data["ai_key_pool"]
            assert len(pool) == 3

            assert pool[0] == {
                "slot_id": "gemini#1",
                "masked_key": "...1111",
                "model": "gemini-2.5-flash",
                "status": "active",
                "cooldown_remaining_seconds": 0,
                "last_error_code": None,
            }

            assert pool[1]["slot_id"] == "gemini#2"
            assert pool[1]["masked_key"] == "...2222"
            assert pool[1]["model"] == "gemini-2.5-flash"
            assert pool[1]["status"] == "cooldown"
            assert 1 <= pool[1]["cooldown_remaining_seconds"] <= 46
            assert pool[1]["last_error_code"] == "AI_RATE_LIMITED"

            assert pool[2]["slot_id"] == "gemini#3"
            assert pool[2]["masked_key"] == "...3333"
            assert pool[2]["model"] == "gemini-2.5-flash"
            assert pool[2]["status"] == "disabled"
            assert 86390 <= pool[2]["cooldown_remaining_seconds"] <= 86400
            assert pool[2]["last_error_code"] == "AI_KEY_INVALID"
        finally:
            fastapi_app.dependency_overrides.clear()
