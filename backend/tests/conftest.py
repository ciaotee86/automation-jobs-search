"""Shared pytest fixtures for unit and API integration tests."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

import backend.db.models  # noqa: F401 - register all ORM models on Base.metadata
from backend.apps.api.main import create_app
from backend.core.config import Settings, get_settings, reset_settings_cache
from backend.db.base import Base
from backend.db.seed import seed_defaults
from backend.db.session import dispose_engine, get_session_factory, init_engine

TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"
TEST_AUTH_SECRET_KEY = "test-auth-secret-key-at-least-32-chars-0001"  # noqa: S105
TEST_TOKEN_ENCRYPTION_KEY = "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY="  # noqa: S105
TEST_OPERATOR_USERNAME = "operator"
TEST_OPERATOR_PASSWORD = "TestOperatorPass!2026"  # noqa: S105
# Precomputed scrypt(n=16384, r=8, p=1) hash for TEST_OPERATOR_PASSWORD
TEST_OPERATOR_PASSWORD_HASH = (
    "scrypt$16384$8$1$MDEyMzQ1Njc4OWFiY2RlZg=="  # noqa: S105
    "$td1B1Hnhv2jJkoy8oIkGvhe8r3l6wGuR9AwGOlHKBVk="
)


@pytest.fixture(autouse=True)
def _isolate_settings_cache() -> Iterator[None]:
    """Ensure cached Settings never leak across tests."""
    reset_settings_cache()
    yield
    reset_settings_cache()


@pytest.fixture
def test_settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Explicit fail-closed test Settings with isolated secrets and SQLite URL."""
    env_overrides = {
        "APP_ENV": "local",
        "DATABASE_URL": TEST_DATABASE_URL,
        "REDIS_URL": "redis://localhost:6379/15",
        "AUTH_SECRET_KEY": TEST_AUTH_SECRET_KEY,
        "TOKEN_ENCRYPTION_KEY": TEST_TOKEN_ENCRYPTION_KEY,
        "OPERATOR_USERNAME": TEST_OPERATOR_USERNAME,
        "OPERATOR_PASSWORD_HASH": TEST_OPERATOR_PASSWORD_HASH,
        "OPERATOR_PASSWORD": "",
        "OUTREACH_MODE": "shadow",
        "GMAIL_MCP_ALLOW_SEND": "false",
        "OUTREACH_GLOBAL_PAUSE": "true",
        "DISCOVERY_PAUSE": "false",
        "AI_PAUSE": "false",
    }
    for key, value in env_overrides.items():
        monkeypatch.setenv(key, value)

    reset_settings_cache()
    return Settings(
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
        discovery_pause=False,
        ai_pause=False,
    )


@pytest_asyncio.fixture
async def db_engine() -> AsyncIterator[AsyncEngine]:
    """Initialize in-memory SQLite engine, create all tables, and run seed_defaults."""
    engine = init_engine(TEST_DATABASE_URL)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = get_session_factory()
    async with factory() as session:
        await seed_defaults(session)

    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await dispose_engine()


@pytest_asyncio.fixture
async def db_session(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Provide an AsyncSession bound to the seeded in-memory SQLite engine."""
    factory = get_session_factory()
    async with factory() as session:
        yield session


@pytest_asyncio.fixture
async def app(db_engine: AsyncEngine, test_settings: Settings) -> AsyncIterator[FastAPI]:
    """Create FastAPI app wired to test_settings and seeded in-memory SQLite."""
    fastapi_app = create_app(custom_settings=test_settings)
    fastapi_app.dependency_overrides[get_settings] = lambda: test_settings
    try:
        yield fastapi_app
    finally:
        fastapi_app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    """Provide an HTTPX AsyncClient backed by ASGITransport(app=app)."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as async_client:
        yield async_client


@pytest_asyncio.fixture
async def auth_headers(client: AsyncClient) -> dict[str, str]:
    """Authenticate test operator via /api/v1/auth/login and return Bearer headers."""
    response = await client.post(
        "/api/v1/auth/login",
        json={
            "username": TEST_OPERATOR_USERNAME,
            "password": TEST_OPERATOR_PASSWORD,
        },
    )
    assert response.status_code == 200, f"Login fixture failed: {response.text}"
    token = response.json()["data"]["access_token"]
    return {"Authorization": f"Bearer {token}"}
