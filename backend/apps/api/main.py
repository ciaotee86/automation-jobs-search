"""FastAPI application entrypoint, middleware, exception handlers, and v1 routing."""

from __future__ import annotations

import re
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from backend.apps.api.routes import (
    audit,
    auth,
    capabilities,
    dashboard,
    dlq,
    health,
    jobs,
    outreach,
    priority_queue,
    settings as settings_routes,
    sources as sources_routes,
    suppressions,
)
from backend.core.config import Settings, get_settings
from backend.core.errors import AppError
from backend.core.logging import (
    bind_log_context,
    clear_log_context,
    configure_logging,
    get_logger,
    redact_secrets,
)
from backend.core.security import (
    LoginRateLimiter,
    TokenRevocationStore,
    aclose_rate_limit_redis_clients,
)
from backend.db.session import dispose_engine, init_engine
from backend.integrations.gemini.client import aclose_cached_sdk_clients

logger = get_logger(__name__)
_CORRELATION_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _extract_correlation_id(request: Request) -> str:
    candidate = request.headers.get("X-Correlation-ID") or request.headers.get("X-Request-ID")
    if candidate and _CORRELATION_ID_RE.match(candidate.strip()):
        return candidate.strip()
    return str(uuid.uuid4())


class CorrelationAndSecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach correlation/request IDs, bind log context, and enforce security headers."""

    def __init__(self, app: Any, *, service_name: str = "api") -> None:
        super().__init__(app)
        self.service_name = service_name

    async def dispatch(self, request: Request, call_next: Any) -> Any:
        request_id = _extract_correlation_id(request)
        request.state.request_id = request_id
        request.state.correlation_id = request_id
        tokens = bind_log_context(correlation_id=request_id, service=self.service_name)
        try:
            response = await call_next(request)
        finally:
            clear_log_context(tokens)

        response.headers["X-Request-ID"] = request_id
        response.headers["X-Correlation-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    cfg = custom_settings or get_settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        configure_logging(level=cfg.log_level, service=cfg.service_name)
        init_engine(cfg.database_url)
        logger.info(
            "API startup complete",
            extra={
                "app_env": cfg.app_env,
                "outreach_mode": cfg.outreach_mode,
                "outreach_global_pause": cfg.outreach_global_pause,
            },
        )
        try:
            yield
        finally:
            await aclose_rate_limit_redis_clients()
            await aclose_cached_sdk_clients()
            await dispose_engine()
            logger.info("API shutdown complete")

    is_local = cfg.app_env == "local"
    app = FastAPI(
        title=cfg.app_name,
        version="1.0.0",
        description="Backend REST API for IT Freelance Job Hunter (Shadow Mode default).",
        docs_url="/docs" if is_local else None,
        redoc_url="/redoc" if is_local else None,
        openapi_url="/openapi.json" if is_local else None,
        lifespan=lifespan,
    )
    app.state.login_rate_limiter = LoginRateLimiter()
    app.state.token_revocation_store = TokenRevocationStore()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Correlation-ID", "X-Request-ID"],
        expose_headers=["X-Request-ID", "X-Correlation-ID"],
    )
    app.add_middleware(CorrelationAndSecurityHeadersMiddleware, service_name=cfg.service_name)

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        request_id = str(getattr(request.state, "request_id", "") or "")
        safe_details = redact_secrets(exc.details)
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": exc.code,
                    "message": exc.message,
                    "details": safe_details,
                },
                "meta": {"request_id": request_id},
            },
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        request_id = str(getattr(request.state, "request_id", "") or "")
        sanitized_errors = []
        for err in exc.errors():
            loc = [str(part) for part in err.get("loc", ())]
            sanitized_errors.append(
                {
                    "field": ".".join(loc),
                    "message": str(err.get("msg", "Invalid input")),
                    "type": str(err.get("type", "value_error")),
                }
            )
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "Request validation failed.",
                    "details": {"errors": sanitized_errors},
                },
                "meta": {"request_id": request_id},
            },
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        request_id = str(getattr(request.state, "request_id", "") or "")
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": f"HTTP_{exc.status_code}",
                    "message": str(exc.detail),
                    "details": {},
                },
                "meta": {"request_id": request_id},
            },
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        request_id = str(getattr(request.state, "request_id", "") or "")
        logger.exception("Unhandled exception in API", extra={"error_type": type(exc).__name__})
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "INTERNAL_ERROR",
                    "message": "An unexpected internal error occurred.",
                    "details": {},
                },
                "meta": {"request_id": request_id},
            },
        )

    api_prefix = cfg.api_v1_prefix.rstrip("/")
    app.include_router(health.router, prefix=api_prefix)
    app.include_router(auth.router, prefix=api_prefix)
    app.include_router(settings_routes.router, prefix=api_prefix)
    app.include_router(capabilities.router, prefix=api_prefix)
    app.include_router(audit.router, prefix=api_prefix)
    app.include_router(dlq.router, prefix=api_prefix)
    app.include_router(sources_routes.router, prefix=api_prefix)
    app.include_router(jobs.router, prefix=api_prefix)
    app.include_router(priority_queue.router, prefix=api_prefix)
    app.include_router(suppressions.router, prefix=api_prefix)
    app.include_router(outreach.router, prefix=api_prefix)
    app.include_router(dashboard.router, prefix=api_prefix)

    return app


app = create_app()
