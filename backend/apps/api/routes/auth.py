"""Operator authentication endpoints (JWT)."""

from __future__ import annotations

import hmac
import ipaddress
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from backend.apps.api.deps import get_current_operator, get_token_revocation_store
from backend.apps.api.schemas import (
    ApiResponse,
    LoginRequest,
    OperatorProfile,
    TokenData,
    envelope,
)
from backend.core.config import Settings, get_settings
from backend.core.errors import AuthenticationError, RateLimitError
from backend.core.logging import get_logger
from backend.core.security import (
    LoginRateLimiter,
    create_access_token,
    verify_password,
)

router = APIRouter(prefix="/auth", tags=["Auth"])
logger = get_logger(__name__)
_FALLBACK_LOGIN_LIMITER = LoginRateLimiter()


def _get_login_rate_limiter(request: Request) -> LoginRateLimiter:
    limiter = getattr(request.app.state, "login_rate_limiter", None)
    return limiter if isinstance(limiter, LoginRateLimiter) else _FALLBACK_LOGIN_LIMITER


def _client_rate_limit_key(request: Request, settings: Settings | None = None) -> str:
    resolved_settings = settings or get_settings()
    if resolved_settings.trust_cloudflare_headers:
        cf_ip = request.headers.get("CF-Connecting-IP")
        if cf_ip and cf_ip.strip():
            try:
                return str(ipaddress.ip_address(cf_ip.strip()))
            except ValueError:
                pass
    host = request.client.host if request.client and request.client.host else "unknown"
    return host.strip() or "unknown"


def _verify_operator_credentials(username: str, password: str, settings: Settings) -> bool:
    """Verify operator username and password fail-closed with constant-time comparison."""
    expected_user = settings.operator_username.strip()
    if not expected_user:
        return False
    user_matches = hmac.compare_digest(username.encode("utf-8"), expected_user.encode("utf-8"))

    pwd_hash = settings.operator_password_hash.strip()
    if pwd_hash:
        if pwd_hash.lower().startswith("replace_with_"):
            return False
        password_matches = verify_password(password, pwd_hash)
    elif settings.app_env == "local" and settings.operator_password:
        if settings.operator_password.strip().lower().startswith("replace_with_"):
            return False
        password_matches = hmac.compare_digest(
            password.encode("utf-8"),
            settings.operator_password.encode("utf-8"),
        )
    else:
        # Fail closed when no operator hash (or local plaintext fallback) is configured
        return False

    return user_matches and password_matches


@router.post("/login", response_model=ApiResponse[TokenData])
async def login(
    request: Request,
    body: LoginRequest,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    """Authenticate operator credentials and issue a signed JWT."""
    limiter = _get_login_rate_limiter(request)
    client_key = _client_rate_limit_key(request, settings=settings)
    allowed, retry_after = await limiter.check_allowed(
        client_key,
        redis_url=settings.redis_url,
    )
    if not allowed:
        logger.warning(
            "Operator login rate limited",
            extra={"username": body.username, "retry_after_seconds": retry_after},
        )
        raise RateLimitError(
            "Too many failed login attempts. Please try again later.",
            details={"retry_after_seconds": retry_after},
        )

    if not _verify_operator_credentials(body.username, body.password, settings):
        await limiter.record_failure(client_key, redis_url=settings.redis_url)
        logger.warning("Operator authentication failed", extra={"username": body.username})
        raise AuthenticationError("Invalid username or password.")

    await limiter.reset(client_key, redis_url=settings.redis_url)

    token = create_access_token(
        subject=body.username,
        role="operator",
        expires_minutes=settings.access_token_expire_minutes,
        secret_key=settings.auth_secret_key,
        algorithm=settings.auth_algorithm,
    )
    profile = OperatorProfile(
        username=body.username,
        role="operator",
        outreach_mode=settings.outreach_mode,
        outreach_global_pause=settings.outreach_global_pause,
        gmail_mcp_allow_send=settings.gmail_mcp_allow_send,
    )
    data = TokenData(
        access_token=token,
        token_type="bearer",
        expires_in_seconds=settings.access_token_expire_minutes * 60,
        operator=profile,
    )
    logger.info("Operator authenticated", extra={"username": body.username})
    return envelope(request, data.model_dump(mode="json"))


@router.get("/me", response_model=ApiResponse[OperatorProfile])
async def me(
    request: Request,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
) -> dict:
    """Return the authenticated operator profile and active safety flags."""
    return envelope(request, operator.model_dump(mode="json"))


@router.post("/logout", response_model=ApiResponse[dict[str, bool]])
async def logout(
    request: Request,
    operator: Annotated[OperatorProfile, Depends(get_current_operator)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    """Revoke current JWT jti and acknowledge operator sign-out."""
    token_payload = getattr(request.state, "token_payload", None)
    if isinstance(token_payload, dict) and token_payload.get("jti"):
        revocation_store = get_token_revocation_store(request)
        await revocation_store.revoke(
            str(token_payload["jti"]),
            token_payload.get("exp"),
            redis_url=settings.redis_url,
        )
    logger.info("Operator signed out", extra={"username": operator.username})
    return envelope(request, {"logged_out": True})
