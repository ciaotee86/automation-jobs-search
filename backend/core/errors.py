"""Domain exception hierarchy mapped to unified API error envelopes."""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    """Base application error carrying stable error code and HTTP status."""

    status_code: int = 500
    code: str = "INTERNAL_ERROR"
    default_message: str = "An unexpected error occurred."

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.message = message or self.default_message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        self.details: dict[str, Any] = details if details is not None else {}
        super().__init__(self.message)

    def to_response_body(self, request_id: str | None = None) -> dict[str, Any]:
        """Serialize into the canonical API error envelope."""
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "details": self.details,
            },
            "meta": {
                "request_id": request_id or "",
            },
        }


class SendBlockedError(AppError):
    """Raised when an outreach send or unsafe mode switch is blocked fail-closed."""

    status_code = 403
    code = "SEND_BLOCKED"
    default_message = "Sending is disabled in Shadow Mode."


class PolicyViolationError(AppError):
    """Raised when a compliance, security, or configuration gate rejects an operation."""

    status_code = 403
    code = "POLICY_VIOLATION"
    default_message = "Action rejected by policy gate."


class AuthenticationError(AppError):
    """Raised when operator credentials or JWT token verification fails."""

    status_code = 401
    code = "UNAUTHORIZED"
    default_message = "Authentication failed or token is invalid."


class NotFoundError(AppError):
    """Raised when a requested domain entity does not exist."""

    status_code = 404
    code = "NOT_FOUND"
    default_message = "Requested resource was not found."


class ValidationFailedError(AppError):
    """Raised when semantic or boundary validation fails."""

    status_code = 422
    code = "VALIDATION_ERROR"
    default_message = "Validation failed."


class ConflictError(AppError):
    """Raised on duplicate entities or invalid state transitions."""

    status_code = 409
    code = "CONFLICT"
    default_message = "Resource state conflict."


class RateLimitError(AppError):
    """Raised when per-source or endpoint rate limits are exceeded."""

    status_code = 429
    code = "RATE_LIMITED"
    default_message = "Rate limit exceeded."


class ServiceUnavailableError(AppError):
    """Raised when a required backend dependency (PostgreSQL/Redis) is unavailable."""

    status_code = 503
    code = "SERVICE_UNAVAILABLE"
    default_message = "Required backend service is unavailable."
