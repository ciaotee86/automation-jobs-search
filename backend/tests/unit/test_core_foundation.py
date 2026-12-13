"""Unit tests for core config fail-closed defaults, log redaction, crypto, and retry backoff."""

from __future__ import annotations

import io
import json
import logging
import random

import pytest

from backend.core.config import Settings, reset_settings_cache
from backend.core.errors import AuthenticationError, PolicyViolationError, ValidationFailedError
from backend.core.logging import (
    REDACTED,
    JsonLogFormatter,
    SecretRedactionFilter,
    bind_log_context,
    clear_log_context,
    redact_secrets,
)
from backend.core.security import (
    create_access_token,
    decrypt_secret,
    encrypt_secret,
    hash_password,
    verify_access_token,
    verify_password,
)
from backend.modules.queueing.retry import RetryPolicy, compute_backoff_delay, should_retry


class TestFailClosedSettings:
    """Verify runtime safety defaults fail closed when env vars are missing or invalid."""

    def test_defaults_fail_closed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for var in (
            "OUTREACH_MODE",
            "GMAIL_MCP_ALLOW_SEND",
            "OUTREACH_GLOBAL_PAUSE",
            "DISCOVERY_PAUSE",
            "AI_PAUSE",
        ):
            monkeypatch.delenv(var, raising=False)

        cfg = Settings(_env_file=None)

        assert cfg.OUTREACH_MODE == "shadow"
        assert cfg.outreach_mode == "shadow"
        assert cfg.GMAIL_MCP_ALLOW_SEND is False
        assert cfg.gmail_mcp_allow_send is False
        assert cfg.OUTREACH_GLOBAL_PAUSE is True
        assert cfg.outreach_global_pause is True
        assert cfg.is_outreach_send_permitted_by_env() is False

    @pytest.mark.parametrize(
        ("mode_val", "allow_send_val", "global_pause_val"),
        [
            ("", "", ""),
            ("invalid_mode", "not_a_bool", "ambiguous"),
            ("CONTROLLED_AUTO", "maybe", "maybe"),
        ],
    )
    def test_invalid_or_empty_safety_env_values_fail_closed(
        self,
        monkeypatch: pytest.MonkeyPatch,
        mode_val: str,
        allow_send_val: str,
        global_pause_val: str,
    ) -> None:
        monkeypatch.setenv("OUTREACH_MODE", mode_val)
        monkeypatch.setenv("GMAIL_MCP_ALLOW_SEND", allow_send_val)
        monkeypatch.setenv("OUTREACH_GLOBAL_PAUSE", global_pause_val)

        cfg = Settings(_env_file=None)

        assert cfg.OUTREACH_MODE == "shadow"
        assert cfg.GMAIL_MCP_ALLOW_SEND is False
        assert cfg.OUTREACH_GLOBAL_PAUSE is True
        assert cfg.is_outreach_send_permitted_by_env() is False

    def test_send_permitted_only_when_all_gates_explicitly_open(self) -> None:
        open_cfg = Settings(
            _env_file=None,
            outreach_mode="approval",
            gmail_mcp_allow_send=True,
            outreach_global_pause=False,
        )
        assert open_cfg.is_outreach_send_permitted_by_env() is True

        blocked_by_pause = Settings(
            _env_file=None,
            outreach_mode="auto",
            gmail_mcp_allow_send=True,
            outreach_global_pause=True,
        )
        assert blocked_by_pause.is_outreach_send_permitted_by_env() is False

        blocked_by_allow_send = Settings(
            _env_file=None,
            outreach_mode="auto",
            gmail_mcp_allow_send=False,
            outreach_global_pause=False,
        )
        assert blocked_by_allow_send.is_outreach_send_permitted_by_env() is False


class TestLoggingSecretRedaction:
    """Verify configured secrets and auth headers never leak into formatted JSON logs."""

    def test_formatted_json_logs_never_contain_secrets_or_bearer_token(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        gemini_val = "AIzaSyTestSecretKeyValue1234567890abcd"
        gmail_secret_val = "GOCSPX-TestClientSecret987654321"  # noqa: S105
        gmail_refresh_val = "1//0gTestRefreshTokenValueXYZ123456789"
        auth_secret_val = "test-jwt-signing-secret-must-redact-999"  # noqa: S105
        bearer_jwt = (
            "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"
            ".eyJzdWIiOiJvcGVyYXRvciJ9"
            ".sigTestValue1234"
        )

        monkeypatch.setenv("GEMINI_API_KEY", gemini_val)
        monkeypatch.setenv("GMAIL_CLIENT_SECRET", gmail_secret_val)
        monkeypatch.setenv("GMAIL_REFRESH_TOKEN", gmail_refresh_val)
        monkeypatch.setenv("AUTH_SECRET_KEY", auth_secret_val)
        reset_settings_cache()

        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(JsonLogFormatter(default_service="api"))
        handler.addFilter(SecretRedactionFilter())

        test_logger = logging.getLogger("test.secret.redaction")
        test_logger.handlers.clear()
        test_logger.propagate = False
        test_logger.setLevel(logging.INFO)
        test_logger.addHandler(handler)

        tokens = bind_log_context(correlation_id="corr-secret-test-1", service="api")
        try:
            test_logger.info(
                f"Outbound call failed: GEMINI_API_KEY={gemini_val} "
                f"GMAIL_CLIENT_SECRET={gmail_secret_val} "
                f"GMAIL_REFRESH_TOKEN={gmail_refresh_val} "
                f"AUTH_SECRET_KEY={auth_secret_val} "
                f"Authorization: Bearer {bearer_jwt}",
                extra={
                    "gemini_api_key": gemini_val,
                    "gmail_client_secret": gmail_secret_val,
                    "gmail_refresh_token": gmail_refresh_val,
                    "auth_secret_key": auth_secret_val,
                    "authorization": f"Bearer {bearer_jwt}",
                    "nested": {
                        "header": f"Authorization: Bearer {bearer_jwt}",
                        "token_count": 42,
                    },
                    "token_count": 42,
                },
            )
        finally:
            clear_log_context(tokens)

        raw_log_line = stream.getvalue().strip()
        parsed = json.loads(raw_log_line)

        for secret_value in (
            gemini_val,
            gmail_secret_val,
            gmail_refresh_val,
            auth_secret_val,
            bearer_jwt,
        ):
            assert secret_value not in raw_log_line

        assert parsed["level"] == "INFO"
        assert parsed["service"] == "api"
        assert parsed["correlation_id"] == "corr-secret-test-1"
        assert REDACTED in parsed["message"]

        extra = parsed["extra"]
        assert extra["gemini_api_key"] == REDACTED
        assert extra["gmail_client_secret"] == REDACTED
        assert extra["gmail_refresh_token"] == REDACTED
        assert extra["auth_secret_key"] == REDACTED
        assert extra["authorization"] == REDACTED
        assert bearer_jwt not in extra["nested"]["header"]
        assert REDACTED in extra["nested"]["header"]
        # Safe token usage counters remain visible
        assert extra["token_count"] == 42
        assert extra["nested"]["token_count"] == 42

    def test_redact_secrets_masks_inline_assignments_and_url_passwords(self) -> None:
        raw_payload = {
            "env_dump": (
                "GEMINI_API_KEY=plainKey12345 "
                "GMAIL_CLIENT_SECRET=plainClientSecret123 "
                "GMAIL_REFRESH_TOKEN=plainRefresh123 "
                "AUTH_SECRET_KEY=plainAuthSecret123"
            ),
            "auth_header": "Authorization: Bearer super.secret.token",
            "db_url": "postgresql+asyncpg://postgres:dbSecretPass99@localhost:5432/jobhunter",
        }

        sanitized = redact_secrets(raw_payload, _extra_secrets=[])

        for leaked in (
            "plainKey12345",
            "plainClientSecret123",
            "plainRefresh123",
            "plainAuthSecret123",
            "super.secret.token",
            "dbSecretPass99",
        ):
            assert leaked not in json.dumps(sanitized)

        assert "super.secret.token" not in sanitized["auth_header"]
        assert "[REDACTED]" in sanitized["auth_header"]
        assert sanitized["db_url"] == "postgresql+asyncpg://postgres:[REDACTED]@localhost:5432/jobhunter"


class TestSecurityCrypto:
    """Verify Fernet encryption roundtrip, password hashing, and JWT verification."""

    def test_fernet_encrypt_decrypt_roundtrip_and_wrong_key_fails_closed(self) -> None:
        key_a = "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY="
        key_b = "ZmVkY2JhOTg3NjU0MzIxMGZlZGNiYTk4NzY1NDMyMTA="
        plaintext = "1//0g-oauth-refresh-token-confidential"

        ciphertext = encrypt_secret(plaintext, encryption_key=key_a)

        assert isinstance(ciphertext, str)
        assert ciphertext != plaintext
        assert plaintext not in ciphertext
        assert decrypt_secret(ciphertext, encryption_key=key_a) == plaintext

        with pytest.raises(PolicyViolationError):
            decrypt_secret(ciphertext, encryption_key=key_b)

        with pytest.raises(PolicyViolationError):
            decrypt_secret(ciphertext[:-4] + "AAAA", encryption_key=key_a)

        with pytest.raises(ValidationFailedError):
            encrypt_secret("", encryption_key=key_a)

    def test_password_hash_and_verify_success_and_failure(self) -> None:
        raw_password = "CorrectHorseBatteryStaple!2026"  # noqa: S105
        hashed = hash_password(raw_password)

        assert hashed.startswith("scrypt$16384$8$1$")
        assert raw_password not in hashed
        assert verify_password(raw_password, hashed) is True
        assert verify_password("WrongPassword!2026", hashed) is False
        assert verify_password("", hashed) is False
        assert verify_password(raw_password, "not-a-valid-hash") is False

    def test_jwt_create_and_verify_roundtrip(self) -> None:
        secret = "test-jwt-secret-key-at-least-32-bytes-01"  # noqa: S105
        wrong_secret = "different-jwt-secret-key-at-least-32-bytes"  # noqa: S105

        token = create_access_token(
            "operator",
            role="operator",
            expires_minutes=30,
            secret_key=secret,
            algorithm="HS256",
        )
        claims = verify_access_token(token, secret_key=secret, algorithms=["HS256"])

        assert claims["sub"] == "operator"
        assert claims["role"] == "operator"
        assert claims["exp"] > claims["iat"]

        with pytest.raises(AuthenticationError):
            verify_access_token(token, secret_key=wrong_secret, algorithms=["HS256"])

        with pytest.raises(PolicyViolationError):
            create_access_token("operator", secret_key="")


class TestBoundedRetryBackoff:
    """Verify bounded exponential backoff and jitter limits."""

    def test_exponential_backoff_without_jitter_respects_base_and_cap(self) -> None:
        delays = [
            compute_backoff_delay(
                attempt,
                base_delay=2.0,
                max_delay=10.0,
                exponential_base=2.0,
                jitter_ratio=0.0,
            )
            for attempt in (1, 2, 3, 4, 5)
        ]
        assert delays == [2.0, 4.0, 8.0, 10.0, 10.0]

    def test_backoff_with_jitter_stays_within_bounded_range(self) -> None:
        policy = RetryPolicy(
            max_attempts=5,
            base_delay_seconds=2.0,
            max_delay_seconds=12.0,
            exponential_base=2.0,
            jitter_ratio=0.25,
        )
        rng = random.Random(20261213)  # noqa: S311

        attempt1_samples = [policy.next_delay(1, rng=rng) for _ in range(40)]
        assert all(1.5 <= d <= 2.5 for d in attempt1_samples)
        assert len(set(attempt1_samples)) > 1

        capped_samples = [policy.next_delay(8, rng=rng) for _ in range(40)]
        assert all(9.0 <= d <= 12.0 for d in capped_samples)

        for attempt in range(1, 10):
            delay = policy.next_delay(attempt, rng=rng)
            assert 1.5 <= delay <= 12.0

    def test_should_retry_enforces_max_attempts(self) -> None:
        policy = RetryPolicy(max_attempts=3)
        assert should_retry(1, 3) is True
        assert policy.should_retry(1) is True
        assert policy.should_retry(2) is True
        assert policy.should_retry(3) is False
        assert policy.should_retry(4) is False
