"""Runtime configuration with fail-closed Shadow Mode defaults."""

from __future__ import annotations

import json
import os
from functools import lru_cache
from typing import Annotated, Any, Literal
from urllib.parse import unquote, urlsplit

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

OutreachModeLiteral = Literal["shadow", "approval", "auto"]
ClassifierV2ModeLiteral = Literal["off", "shadow", "active"]
AppEnvLiteral = Literal["local", "staging", "production"]

_TRUTHY_STRINGS = frozenset({"1", "true", "yes", "on"})
_FALSY_STRINGS = frozenset({"0", "false", "no", "off", ""})


def _parse_bool_fail_closed(value: Any, *, default_on_empty: bool, strict_default: bool | None = None) -> bool:
    """Parse booleans safely; fail closed when empty or ambiguous."""
    if value is None:
        return default_on_empty
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized == "":
            return default_on_empty
        if normalized in _TRUTHY_STRINGS:
            return True
        if normalized in _FALSY_STRINGS:
            return False
    if strict_default is not None:
        return strict_default
    raise ValueError(f"Invalid boolean configuration value: {value!r}")


def _parse_string_list(value: Any, *, field_name: str) -> list[str]:
    """Parse a JSON array or comma-separated string into a deduplicated list."""
    if value is None or value == "":
        return []
    items: list[str]
    if isinstance(value, (list, tuple)):
        items = [str(item).strip() for item in value]
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        if raw.startswith("["):
            parsed = json.loads(raw)
            if not isinstance(parsed, list):
                raise ValueError(f"{field_name} must be a list or comma-separated string.")
            items = [str(item).strip() for item in parsed]
        else:
            items = [part.strip() for part in raw.split(",")]
    else:
        raise ValueError(f"{field_name} must be a list or comma-separated string.")

    deduped: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item and item not in seen:
            seen.add(item)
            deduped.append(item)
    return deduped


class Settings(BaseSettings):
    """Application runtime settings loaded from environment variables.

    Safety posture defaults fail closed:
    - outreach_mode = "shadow"
    - gmail_mcp_allow_send = False
    - outreach_global_pause = True
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        populate_by_name=True,
    )

    # Application
    app_name: str = Field(default="IT Freelance Job Hunter", validation_alias=AliasChoices("APP_NAME", "app_name"))
    app_env: AppEnvLiteral = Field(default="local", validation_alias=AliasChoices("APP_ENV", "app_env"))
    api_v1_prefix: str = Field(default="/api/v1", validation_alias=AliasChoices("API_V1_PREFIX", "api_v1_prefix"))
    debug: bool = Field(default=False, validation_alias=AliasChoices("DEBUG", "debug"))
    service_name: str = Field(default="api", validation_alias=AliasChoices("SERVICE_NAME", "service_name"))
    log_level: str = Field(default="INFO", validation_alias=AliasChoices("LOG_LEVEL", "log_level"))
    timezone: str = Field(
        default="Asia/Ho_Chi_Minh",
        validation_alias=AliasChoices("APP_TIMEZONE", "TIMEZONE", "app_timezone", "timezone"),
    )
    language_preference: str = Field(
        default="en", validation_alias=AliasChoices("LANGUAGE_PREFERENCE", "language_preference")
    )

    # Database & Redis
    database_url: str = Field(
        default="postgresql+asyncpg://postgres:postgres@localhost:5432/job_hunter",
        validation_alias=AliasChoices("DATABASE_URL", "database_url"),
    )
    redis_url: str = Field(
        default="redis://localhost:6379/0",
        validation_alias=AliasChoices("REDIS_URL", "redis_url"),
    )
    postgres_password: str = Field(
        default="", repr=False, validation_alias=AliasChoices("POSTGRES_PASSWORD", "postgres_password")
    )
    redis_password: str = Field(
        default="", repr=False, validation_alias=AliasChoices("REDIS_PASSWORD", "redis_password")
    )

    # Secrets (never included in repr or routine logs)
    gemini_api_key: str = Field(
        default="", repr=False, validation_alias=AliasChoices("GEMINI_API_KEY", "gemini_api_key")
    )
    gemini_api_keys: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        repr=False,
        validation_alias=AliasChoices("GEMINI_API_KEYS", "gemini_api_keys"),
    )
    gemini_model: str = Field(
        default="gemini-3.5-flash-lite", validation_alias=AliasChoices("GEMINI_MODEL", "gemini_model")
    )
    gemini_fallback_models: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        validation_alias=AliasChoices("GEMINI_FALLBACK_MODELS", "gemini_fallback_models"),
    )
    gemini_rotation_strategy: Literal["sticky", "round_robin"] = Field(
        default="sticky",
        validation_alias=AliasChoices("GEMINI_ROTATION_STRATEGY", "gemini_rotation_strategy"),
    )
    gemini_cooldown_rpm_seconds: int = Field(
        default=65,
        ge=5,
        le=3600,
        validation_alias=AliasChoices("GEMINI_COOLDOWN_RPM_SECONDS", "gemini_cooldown_rpm_seconds"),
    )
    gemini_cooldown_rpd_seconds: int = Field(
        default=3600,
        ge=60,
        le=86400,
        validation_alias=AliasChoices("GEMINI_COOLDOWN_RPD_SECONDS", "gemini_cooldown_rpd_seconds"),
    )
    gmail_client_id: str = Field(
        default="", repr=False, validation_alias=AliasChoices("GMAIL_CLIENT_ID", "gmail_client_id")
    )
    gmail_client_secret: str = Field(
        default="", repr=False, validation_alias=AliasChoices("GMAIL_CLIENT_SECRET", "gmail_client_secret")
    )
    gmail_refresh_token: str = Field(
        default="", repr=False, validation_alias=AliasChoices("GMAIL_REFRESH_TOKEN", "gmail_refresh_token")
    )
    gmail_sender_email: str = Field(
        default="",
        validation_alias=AliasChoices("GMAIL_SENDER_EMAIL", "GMAIL_FROM_EMAIL", "gmail_sender_email"),
    )
    auth_secret_key: str = Field(
        default="", repr=False, validation_alias=AliasChoices("AUTH_SECRET_KEY", "auth_secret_key")
    )
    token_encryption_key: str = Field(
        default="", repr=False, validation_alias=AliasChoices("TOKEN_ENCRYPTION_KEY", "token_encryption_key")
    )
    cloudflare_tunnel_token: str = Field(
        default="",
        repr=False,
        validation_alias=AliasChoices("CLOUDFLARE_TUNNEL_TOKEN", "cloudflare_tunnel_token"),
    )
    backup_encryption_key: str = Field(
        default="",
        repr=False,
        validation_alias=AliasChoices("BACKUP_ENCRYPTION_KEY", "backup_encryption_key"),
    )

    # Operator Auth
    auth_algorithm: Literal["HS256", "HS384", "HS512"] = Field(
        default="HS256",
        validation_alias=AliasChoices("AUTH_ALGORITHM", "auth_algorithm"),
    )
    access_token_expire_minutes: int = Field(
        default=60, ge=5, le=1440, validation_alias=AliasChoices("ACCESS_TOKEN_EXPIRE_MINUTES", "access_token_expire_minutes")
    )
    operator_username: str = Field(
        default="operator", validation_alias=AliasChoices("OPERATOR_USERNAME", "operator_username")
    )
    operator_password_hash: str = Field(
        default="", repr=False, validation_alias=AliasChoices("OPERATOR_PASSWORD_HASH", "operator_password_hash")
    )
    operator_password: str = Field(
        default="", repr=False, validation_alias=AliasChoices("OPERATOR_PASSWORD", "operator_password")
    )

    # CORS
    allowed_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000"],
        validation_alias=AliasChoices("ALLOWED_ORIGINS", "allowed_origins"),
    )

    # Fail-closed Outreach & Pipeline Controls
    outreach_mode: OutreachModeLiteral = Field(
        default="shadow",
        validation_alias=AliasChoices("OUTREACH_MODE", "outreach_mode"),
    )
    classifier_v2_mode: ClassifierV2ModeLiteral = Field(
        default="shadow",
        validation_alias=AliasChoices("CLASSIFIER_V2_MODE", "classifier_v2_mode"),
    )
    gmail_mcp_allow_send: bool = Field(
        default=False,
        validation_alias=AliasChoices("GMAIL_MCP_ALLOW_SEND", "gmail_mcp_allow_send"),
    )
    outreach_global_pause: bool = Field(
        default=True,
        validation_alias=AliasChoices("OUTREACH_GLOBAL_PAUSE", "outreach_global_pause"),
    )
    discovery_pause: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "DISCOVERY_PAUSED",
            "DISCOVERY_PAUSE",
            "discovery_paused",
            "discovery_pause",
        ),
    )
    ai_pause: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "AI_PROCESSING_PAUSED",
            "AI_PAUSE",
            "ai_processing_paused",
            "ai_pause",
        ),
    )

    # Cloudflare / Reverse Proxy Trust
    trust_cloudflare_headers: bool = Field(
        default=False,
        validation_alias=AliasChoices("TRUST_CLOUDFLARE_HEADERS", "trust_cloudflare_headers"),
    )

    # Operational Quotas & Retention
    queue_concurrency: int = Field(
        default=4, ge=1, le=64, validation_alias=AliasChoices("QUEUE_CONCURRENCY", "queue_concurrency")
    )
    ai_batch_max_jobs: int = Field(
        default=10, ge=1, le=30, validation_alias=AliasChoices("AI_BATCH_MAX_JOBS", "ai_batch_max_jobs")
    )
    deep_analysis_daily_quota: int = Field(
        default=20, ge=0, le=500, validation_alias=AliasChoices("DEEP_ANALYSIS_DAILY_QUOTA", "deep_analysis_daily_quota")
    )
    source_default_rate_limit_rpm: int = Field(
        default=10, ge=1, le=600, validation_alias=AliasChoices("SOURCE_DEFAULT_RATE_LIMIT_RPM", "source_default_rate_limit_rpm")
    )
    raw_retention_days: int = Field(
        default=30, ge=1, le=365, validation_alias=AliasChoices("RAW_RETENTION_DAYS", "raw_retention_days")
    )

    # Worker Tick Feature Toggles
    worker_enable_discovery: bool = Field(
        default=True,
        validation_alias=AliasChoices("WORKER_ENABLE_DISCOVERY", "worker_enable_discovery"),
    )
    worker_enable_ai_batch: bool = Field(
        default=True,
        validation_alias=AliasChoices("WORKER_ENABLE_AI_BATCH", "worker_enable_ai_batch"),
    )
    worker_enable_deep_analysis: bool = Field(
        default=True,
        validation_alias=AliasChoices("WORKER_ENABLE_DEEP_ANALYSIS", "worker_enable_deep_analysis"),
    )
    worker_enable_reply_sync: bool = Field(
        default=True,
        validation_alias=AliasChoices("WORKER_ENABLE_REPLY_SYNC", "worker_enable_reply_sync"),
    )
    worker_enable_retention: bool = Field(
        default=True,
        validation_alias=AliasChoices("WORKER_ENABLE_RETENTION", "worker_enable_retention"),
    )
    worker_enable_dlq_retry: bool = Field(
        default=True,
        validation_alias=AliasChoices("WORKER_ENABLE_DLQ_RETRY", "worker_enable_dlq_retry"),
    )

    @field_validator("outreach_mode", mode="before")
    @classmethod
    def _validate_outreach_mode(cls, value: Any) -> str:
        if value is None:
            return "shadow"
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized == "":
                return "shadow"
            if normalized in {"shadow", "approval", "auto"}:
                return normalized
        # Fail closed on unrecognized mode values
        return "shadow"

    @field_validator("classifier_v2_mode", mode="before")
    @classmethod
    def _validate_classifier_v2_mode(cls, value: Any) -> str:
        if value is None:
            return "shadow"
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized == "":
                return "shadow"
            if normalized in {"off", "shadow", "active"}:
                return normalized
        # Fail closed on unrecognized classifier mode values
        return "shadow"

    @field_validator("gmail_mcp_allow_send", mode="before")
    @classmethod
    def _validate_allow_send(cls, value: Any) -> bool:
        return _parse_bool_fail_closed(value, default_on_empty=False, strict_default=False)

    @field_validator("outreach_global_pause", mode="before")
    @classmethod
    def _validate_global_pause(cls, value: Any) -> bool:
        return _parse_bool_fail_closed(value, default_on_empty=True, strict_default=True)

    @field_validator("discovery_pause", "ai_pause", "debug", "trust_cloudflare_headers", mode="before")
    @classmethod
    def _validate_optional_flags(cls, value: Any) -> bool:
        return _parse_bool_fail_closed(value, default_on_empty=False, strict_default=False)

    @field_validator(
        "worker_enable_discovery",
        "worker_enable_ai_batch",
        "worker_enable_deep_analysis",
        "worker_enable_reply_sync",
        "worker_enable_retention",
        "worker_enable_dlq_retry",
        mode="before",
    )
    @classmethod
    def _validate_worker_enable_flags(cls, value: Any) -> bool:
        return _parse_bool_fail_closed(value, default_on_empty=True, strict_default=True)

    @field_validator("allowed_origins", mode="before")
    @classmethod
    def _validate_allowed_origins(cls, value: Any) -> list[str]:
        if value is None or value == "":
            return ["http://localhost:3000"]
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        if isinstance(value, str):
            raw = value.strip()
            if raw.startswith("["):
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    return [str(item).strip() for item in parsed if str(item).strip()]
            return [part.strip() for part in raw.split(",") if part.strip()]
        raise ValueError("allowed_origins must be a list or comma-separated string.")

    @field_validator("gemini_api_keys", mode="before")
    @classmethod
    def _validate_gemini_api_keys(cls, value: Any) -> list[str]:
        return _parse_string_list(value, field_name="gemini_api_keys")

    @field_validator("gemini_fallback_models", mode="before")
    @classmethod
    def _validate_gemini_fallback_models(cls, value: Any) -> list[str]:
        return _parse_string_list(value, field_name="gemini_fallback_models")

    @field_validator("gemini_rotation_strategy", mode="before")
    @classmethod
    def _validate_gemini_rotation_strategy(cls, value: Any) -> str:
        if value is None:
            return "sticky"
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized == "":
                return "sticky"
            return normalized
        return str(value)

    @field_validator("app_env", mode="before")
    @classmethod
    def _validate_app_env(cls, value: Any) -> str:
        if value is None or str(value).strip() == "":
            return "local"
        return str(value).strip().lower()

    @model_validator(mode="after")
    def _validate_security_posture(self) -> Settings:
        if self.auth_secret_key.strip().lower().startswith("replace_with_"):
            raise ValueError("AUTH_SECRET_KEY must not use a 'replace_with_' placeholder value.")
        if self.token_encryption_key.strip().lower().startswith("replace_with_"):
            raise ValueError("TOKEN_ENCRYPTION_KEY must not use a 'replace_with_' placeholder value.")
        if self.operator_password_hash.strip().lower().startswith("replace_with_"):
            raise ValueError("OPERATOR_PASSWORD_HASH must not use a 'replace_with_' placeholder value.")
        if self.operator_password.strip().lower().startswith("replace_with_"):
            raise ValueError("OPERATOR_PASSWORD must not use a 'replace_with_' placeholder value.")

        if self.app_env in {"staging", "production"}:
            if len(self.auth_secret_key.strip().encode("utf-8")) < 32:
                raise ValueError(
                    "AUTH_SECRET_KEY must be at least 32 bytes in staging/production."
                )
            if self.operator_password.strip():
                raise ValueError(
                    "Plaintext OPERATOR_PASSWORD is disallowed outside app_env='local'; use OPERATOR_PASSWORD_HASH."
                )
            if not self.token_encryption_key.strip():
                raise ValueError(
                    "TOKEN_ENCRYPTION_KEY is required in staging/production."
                )
            from cryptography.fernet import Fernet

            try:
                Fernet(self.token_encryption_key.strip().encode("utf-8"))
            except Exception as exc:
                raise ValueError(
                    "TOKEN_ENCRYPTION_KEY must be a valid 32-byte URL-safe base64 Fernet key in staging/production."
                ) from exc
        return self

    # Uppercase property aliases for explicit contract compatibility
    @property
    def OUTREACH_MODE(self) -> OutreachModeLiteral:
        return self.outreach_mode

    @property
    def CLASSIFIER_V2_MODE(self) -> ClassifierV2ModeLiteral:
        return self.classifier_v2_mode

    @property
    def GMAIL_MCP_ALLOW_SEND(self) -> bool:
        return self.gmail_mcp_allow_send

    @property
    def OUTREACH_GLOBAL_PAUSE(self) -> bool:
        return self.outreach_global_pause

    @property
    def GEMINI_API_KEY(self) -> str:
        return self.gemini_api_key

    @property
    def GMAIL_CLIENT_SECRET(self) -> str:
        return self.gmail_client_secret

    @property
    def GMAIL_REFRESH_TOKEN(self) -> str:
        return self.gmail_refresh_token

    @property
    def AUTH_SECRET_KEY(self) -> str:
        return self.auth_secret_key

    @property
    def TOKEN_ENCRYPTION_KEY(self) -> str:
        return self.token_encryption_key

    @property
    def DATABASE_URL(self) -> str:
        return self.database_url

    @property
    def REDIS_URL(self) -> str:
        return self.redis_url

    def get_gemini_api_keys(self) -> list[str]:
        """Return configured Gemini API keys from pool, falling back to single key."""
        pool_keys = [
            key.strip()
            for key in self.gemini_api_keys
            if key and key.strip() and not key.strip().lower().startswith("replace_with_")
        ]
        if pool_keys:
            return pool_keys
        single = (self.gemini_api_key or "").strip()
        if single and not single.lower().startswith("replace_with_"):
            return [single]
        return []

    def is_outreach_send_permitted_by_env(self) -> bool:
        """Fail-closed check of environment-level send gates."""
        return (
            self.outreach_mode in {"approval", "auto"}
            and self.gmail_mcp_allow_send is True
            and self.outreach_global_pause is False
        )

    def iter_secret_values(self) -> list[str]:
        """Return non-empty secret strings for log redaction."""
        url_passwords: list[str] = []
        default_db_url = "postgresql+asyncpg://postgres:postgres@localhost:5432/job_hunter"
        for url_val in (self.database_url, self.redis_url):
            if not url_val:
                continue
            if url_val == default_db_url:
                continue
            try:
                parsed = urlsplit(url_val)
            except ValueError:
                continue
            if parsed.password:
                url_passwords.append(parsed.password)
                decoded_pw = unquote(parsed.password)
                if decoded_pw != parsed.password:
                    url_passwords.append(decoded_pw)

        candidates = (
            self.gemini_api_key,
            *self.gemini_api_keys,
            *self.get_gemini_api_keys(),
            self.gmail_client_secret,
            self.gmail_refresh_token,
            self.auth_secret_key,
            self.token_encryption_key,
            self.operator_password_hash,
            self.operator_password,
            self.cloudflare_tunnel_token,
            self.backup_encryption_key,
            self.postgres_password,
            self.redis_password,
            os.getenv("POSTGRES_PASSWORD", ""),
            os.getenv("REDIS_PASSWORD", ""),
            *url_passwords,
        )
        deduped: list[str] = []
        seen: set[str] = set()
        for val in candidates:
            if val and len(val) >= 4 and val not in seen:
                seen.add(val)
                deduped.append(val)
        return deduped


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime Settings instance."""
    return Settings()


def reset_settings_cache() -> None:
    """Clear the cached Settings instance (useful in tests)."""
    get_settings.cache_clear()
