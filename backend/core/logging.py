"""Structured JSON logging with correlation context and automatic secret redaction."""

from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar, Token
from datetime import datetime, timezone
from typing import Any

REDACTED = "[REDACTED]"

_correlation_id_ctx: ContextVar[str | None] = ContextVar("correlation_id", default=None)
_task_id_ctx: ContextVar[str | None] = ContextVar("task_id", default=None)
_entity_id_ctx: ContextVar[str | None] = ContextVar("entity_id", default=None)
_service_ctx: ContextVar[str] = ContextVar("service", default="api")

_EXACT_SENSITIVE_KEYS = frozenset(
    {
        "gemini_api_key",
        "gemini_api_keys",
        "gmail_client_secret",
        "gmail_refresh_token",
        "auth_secret_key",
        "token_encryption_key",
        "authorization",
        "proxy-authorization",
        "x-api-key",
        "x_api_key",
        "api_key",
        "apikey",
        "client_secret",
        "refresh_token",
        "access_token",
        "id_token",
        "password",
        "password_hash",
        "operator_password",
        "operator_password_hash",
        "secret",
        "secret_key",
        "cookie",
        "set-cookie",
        "set_cookie",
        "private_key",
        "fernet_key",
        "cloudflare_tunnel_token",
        "backup_encryption_key",
        "body_text",
        "email_body",
    }
)

_SAFE_TOKEN_KEYS = frozenset(
    {
        "token_count",
        "tokens_used",
        "max_tokens",
        "token_budget",
        "prompt_tokens",
        "completion_tokens",
        "input_tokens",
        "output_tokens",
        "token_jti",
        "token_type",
    }
)

_SENSITIVE_SUBSTRINGS = (
    "secret",
    "password",
    "api_key",
    "apikey",
    "refresh_token",
    "access_token",
    "client_secret",
    "encryption_key",
    "private_key",
    "authorization",
    "credential",
)

_STRING_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Authorization: Bearer <token> or standalone Bearer <token>
    (re.compile(r"(?i)(authorization\s*:\s*bearer\s+)[^\s,;\"']+"), r"\1" + REDACTED),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9\-._~+/]+=*"), r"\1" + REDACTED),
    # Explicit key=value or key: value assignments for sensitive env vars/headers
    (
        re.compile(
            r"(?i)\b(GEMINI_API_KEYS)\b(\s*[:=]\s*)(?:\[[^\]\r\n]*\]|'[^'\r\n]*'|\"[^\"\r\n]*\"|[^\s,;}\]]+(?:,[^\s,;}\]]+)*)"
        ),
        r"\1\2" + REDACTED,
    ),
    (
        re.compile(
            r"(?i)\b(GEMINI_API_KEY|GMAIL_CLIENT_SECRET|GMAIL_REFRESH_TOKEN|AUTH_SECRET_KEY|"
            r"TOKEN_ENCRYPTION_KEY|CLOUDFLARE_TUNNEL_TOKEN|BACKUP_ENCRYPTION_KEY|"
            r"AUTHORIZATION|X-API-KEY|CLIENT_SECRET|REFRESH_TOKEN|"
            r"ACCESS_TOKEN|PASSWORD_HASH|PASSWORD)\b(\s*[:=]\s*)(['\"]?)[^\s,;\"'}\]]+\3"
        ),
        r"\1\2" + REDACTED,
    ),
    # Google API key / OAuth refresh token / JWT signatures
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"), REDACTED),
    (re.compile(r"\b1//[0-9A-Za-z\-_]{20,}\b"), REDACTED),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), REDACTED),
    # Database / Redis URL credentials: scheme://user:pass@host or scheme://:pass@host
    (re.compile(r"([a-zA-Z0-9+.-]+://[^:\s/@]*:)[^@\s]+(@)"), r"\1" + REDACTED + r"\2"),
)

_STANDARD_LOG_RECORD_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "thread",
        "threadName",
        "taskName",
        "correlation_id",
        "task_id",
        "entity_id",
        "service",
    }
)


def _is_sensitive_key(key: str) -> bool:
    normalized = key.strip().lower()
    if normalized in _SAFE_TOKEN_KEYS:
        return False
    if normalized in _EXACT_SENSITIVE_KEYS:
        return True
    return any(sub in normalized for sub in _SENSITIVE_SUBSTRINGS)


def _known_runtime_secrets() -> list[str]:
    try:
        from backend.core.config import get_settings

        return get_settings().iter_secret_values()
    except Exception:
        return []


def redact_string(text: str, extra_secrets: list[str] | None = None) -> str:
    """Strip sensitive tokens, headers, URL credentials, and configured secrets from a string."""
    result = text
    secrets_list = extra_secrets if extra_secrets is not None else _known_runtime_secrets()
    for secret in secrets_list:
        if secret and secret in result:
            result = result.replace(secret, REDACTED)
    for pattern, replacement in _STRING_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def redact_secrets(value: Any, *, _depth: int = 0, _extra_secrets: list[str] | None = None) -> Any:
    """Recursively redact sensitive keys and secret patterns in dicts, lists, and strings."""
    if _depth > 12:
        return REDACTED
    secrets_list = _extra_secrets if _extra_secrets is not None else _known_runtime_secrets()

    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if _is_sensitive_key(key_str):
                sanitized[key_str] = REDACTED
            else:
                sanitized[key_str] = redact_secrets(v, _depth=_depth + 1, _extra_secrets=secrets_list)
        return sanitized
    if isinstance(value, list):
        return [redact_secrets(item, _depth=_depth + 1, _extra_secrets=secrets_list) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_secrets(item, _depth=_depth + 1, _extra_secrets=secrets_list) for item in value)
    if isinstance(value, str):
        return redact_string(value, extra_secrets=secrets_list)
    return value


class SecretRedactionFilter(logging.Filter):
    """Logging filter that strips secrets from log messages, args, and extra attributes."""

    def filter(self, record: logging.LogRecord) -> bool:
        secrets_list = _known_runtime_secrets()
        if isinstance(record.msg, str):
            record.msg = redact_string(record.msg, extra_secrets=secrets_list)
        elif isinstance(record.msg, (dict, list, tuple)):
            record.msg = redact_secrets(record.msg, _extra_secrets=secrets_list)

        if record.args:
            if isinstance(record.args, dict):
                record.args = redact_secrets(record.args, _extra_secrets=secrets_list)
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    redact_secrets(arg, _extra_secrets=secrets_list) for arg in record.args
                )
            else:
                record.args = redact_secrets(record.args, _extra_secrets=secrets_list)

            try:
                formatted_message = record.getMessage()
            except (TypeError, ValueError):
                formatted_message = f"{record.msg} {record.args!r}"
            record.msg = redact_string(formatted_message, extra_secrets=secrets_list)
            record.args = ()
        elif isinstance(record.msg, str):
            record.msg = redact_string(record.msg, extra_secrets=secrets_list)
            record.args = ()
        else:
            record.msg = redact_secrets(record.msg, _extra_secrets=secrets_list)
            record.args = ()

        for attr_name in list(record.__dict__.keys()):
            if attr_name in _STANDARD_LOG_RECORD_ATTRS:
                continue
            if _is_sensitive_key(attr_name):
                record.__dict__[attr_name] = REDACTED
            else:
                record.__dict__[attr_name] = redact_secrets(
                    record.__dict__[attr_name], _extra_secrets=secrets_list
                )
        return True


class JsonLogFormatter(logging.Formatter):
    """Formats log records as single-line JSON with required observability fields."""

    def __init__(self, default_service: str = "api") -> None:
        super().__init__()
        self.default_service = default_service

    def format(self, record: logging.LogRecord) -> str:
        secrets_list = _known_runtime_secrets()
        timestamp = datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat()
        service = getattr(record, "service", None) or _service_ctx.get() or self.default_service
        correlation_id = getattr(record, "correlation_id", None) or _correlation_id_ctx.get()
        task_id = getattr(record, "task_id", None) or _task_id_ctx.get()
        entity_id = getattr(record, "entity_id", None) or _entity_id_ctx.get()

        message = redact_string(record.getMessage(), extra_secrets=secrets_list)

        payload: dict[str, Any] = {
            "timestamp": timestamp,
            "level": record.levelname,
            "service": service,
            "correlation_id": correlation_id,
            "task_id": task_id,
            "entity_id": entity_id,
            "logger": record.name,
            "message": message,
        }

        extra_fields: dict[str, Any] = {}
        for attr_name, attr_val in record.__dict__.items():
            if attr_name in _STANDARD_LOG_RECORD_ATTRS:
                continue
            if _is_sensitive_key(attr_name):
                extra_fields[attr_name] = REDACTED
            else:
                extra_fields[attr_name] = redact_secrets(attr_val, _extra_secrets=secrets_list)

        if extra_fields:
            payload["extra"] = extra_fields

        if record.exc_info:
            payload["exception"] = redact_string(
                self.formatException(record.exc_info), extra_secrets=secrets_list
            )

        return json.dumps(payload, default=str, ensure_ascii=False)


def set_correlation_id(correlation_id: str | None) -> Token[str | None]:
    return _correlation_id_ctx.set(correlation_id)


def get_correlation_id() -> str | None:
    return _correlation_id_ctx.get()


def bind_log_context(
    *,
    correlation_id: str | None = None,
    task_id: str | None = None,
    entity_id: str | None = None,
    service: str | None = None,
) -> dict[str, Token[Any]]:
    """Bind request or worker identifiers into async ContextVars."""
    tokens: dict[str, Token[Any]] = {}
    if correlation_id is not None:
        tokens["correlation_id"] = _correlation_id_ctx.set(correlation_id)
    if task_id is not None:
        tokens["task_id"] = _task_id_ctx.set(task_id)
    if entity_id is not None:
        tokens["entity_id"] = _entity_id_ctx.set(entity_id)
    if service is not None:
        tokens["service"] = _service_ctx.set(service)
    return tokens


def clear_log_context(tokens: dict[str, Token[Any]] | None = None) -> None:
    """Reset ContextVars using saved tokens or clear to defaults."""
    if tokens:
        mapping: dict[str, ContextVar[Any]] = {
            "correlation_id": _correlation_id_ctx,
            "task_id": _task_id_ctx,
            "entity_id": _entity_id_ctx,
            "service": _service_ctx,
        }
        for key, tok in tokens.items():
            var = mapping.get(key)
            if var is not None:
                var.reset(tok)
        return
    _correlation_id_ctx.set(None)
    _task_id_ctx.set(None)
    _entity_id_ctx.set(None)


def configure_logging(level: str = "INFO", service: str = "api") -> None:
    """Configure root logger with JSON output and mandatory secret redaction."""
    _service_ctx.set(service)
    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, level.upper(), logging.INFO))

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonLogFormatter(default_service=service))
    handler.addFilter(SecretRedactionFilter())

    root_logger.handlers.clear()
    root_logger.addHandler(handler)


def get_logger(name: str) -> logging.Logger:
    """Return a logger ensuring secret redaction filter is attached if unconfigured."""
    logger = logging.getLogger(name)
    if not logging.getLogger().handlers:
        configure_logging()
    return logger
