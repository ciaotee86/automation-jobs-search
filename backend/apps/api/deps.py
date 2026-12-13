"""FastAPI dependencies for database sessions, operator auth, and idempotency keys."""

from __future__ import annotations

import inspect
import re
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from backend.apps.api.schemas import OperatorProfile
from backend.core.config import Settings, get_settings
from backend.core.errors import AuthenticationError, ValidationFailedError
from backend.core.security import TokenRevocationStore, verify_access_token
from backend.db.session import get_async_session

_bearer_scheme = HTTPBearer(auto_error=False)
_IDEMPOTENCY_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_FALLBACK_REVOCATION_STORE = TokenRevocationStore()


def get_token_revocation_store(request: Request) -> TokenRevocationStore:
    store = getattr(request.app.state, "token_revocation_store", None)
    return store if isinstance(store, TokenRevocationStore) else _FALLBACK_REVOCATION_STORE


async def get_db() -> AsyncIterator[AsyncSession]:
    """Yield an async SQLAlchemy session from backend.db.session.get_async_session."""
    if inspect.isasyncgenfunction(get_async_session):
        async for session in get_async_session():
            yield session
        return

    async with get_async_session() as session:
        yield session


def get_request_id(request: Request) -> str:
    """Return correlation/request ID attached by middleware."""
    return str(getattr(request.state, "request_id", "") or "")


async def get_current_operator(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> OperatorProfile:
    """Authenticate the current operator from a Bearer JWT token (fail closed)."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthenticationError("Missing or malformed Authorization Bearer token.")

    payload = verify_access_token(
        credentials.credentials,
        secret_key=settings.auth_secret_key,
        algorithms=[settings.auth_algorithm],
    )
    jti = payload.get("jti")
    revocation_store = get_token_revocation_store(request)
    if await revocation_store.is_revoked(
        str(jti) if jti is not None else None,
        redis_url=settings.redis_url,
    ):
        raise AuthenticationError("Access token has been revoked.")

    request.state.token_payload = payload
    return OperatorProfile(
        username=str(payload["sub"]),
        role=str(payload.get("role", "operator")),
        outreach_mode=settings.outreach_mode,
        outreach_global_pause=settings.outreach_global_pause,
        gmail_mcp_allow_send=settings.gmail_mcp_allow_send,
    )


async def require_idempotency_key(
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> str:
    """Require and validate an Idempotency-Key header on mutating/enqueue endpoints."""
    if idempotency_key is None or not idempotency_key.strip():
        raise ValidationFailedError(
            "Idempotency-Key header is required.",
            details={"header": "Idempotency-Key"},
        )
    cleaned = idempotency_key.strip()
    if not _IDEMPOTENCY_PATTERN.match(cleaned):
        raise ValidationFailedError(
            "Idempotency-Key contains invalid characters or exceeds 128 characters.",
            details={"header": "Idempotency-Key"},
        )
    return cleaned
