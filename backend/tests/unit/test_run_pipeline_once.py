"""Unit tests for one-shot pipeline error classification and exit-code behavior."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.exc import InterfaceError, OperationalError

from infra.scripts import run_pipeline_once


def _patch_runtime(
    monkeypatch: pytest.MonkeyPatch,
    *,
    stage_overrides: dict[str, object] | None = None,
) -> tuple[list[str], AsyncMock, AsyncMock, AsyncMock]:
    executed: list[str] = []
    overrides = stage_overrides or {}

    fake_settings = SimpleNamespace(log_level="INFO", database_url="sqlite+aiosqlite:///:memory:", redis_url="")
    fake_redis = SimpleNamespace(close=AsyncMock())
    init_mock = lambda _url: None
    dispose_mock = AsyncMock()
    close_sdk_mock = AsyncMock()

    monkeypatch.setattr(run_pipeline_once, "get_settings", lambda: fake_settings)
    monkeypatch.setattr(run_pipeline_once, "configure_logging", lambda **_kwargs: None)
    monkeypatch.setattr(run_pipeline_once, "bind_log_context", lambda **_kwargs: "token")
    monkeypatch.setattr(run_pipeline_once, "clear_log_context", lambda _tok: None)
    monkeypatch.setattr(run_pipeline_once, "init_engine", init_mock)
    monkeypatch.setattr(run_pipeline_once, "dispose_engine", dispose_mock)
    monkeypatch.setattr(run_pipeline_once, "aclose_cached_sdk_clients", close_sdk_mock)
    monkeypatch.setattr(
        run_pipeline_once,
        "_build_optional_redis_wrapper",
        AsyncMock(return_value=fake_redis),
    )

    stage_attr_map = {
        "discovery": "run_discovery_tick",
        "ingest_raw_records": "_run_ingest_stage",
        "ai_batch": "run_ai_batch_tick",
        "deep_analysis": "run_deep_analysis_tick",
        "gmail_reply_sync": "run_gmail_reply_sync_tick",
        "dlq_retry": "run_dlq_retry_tick",
        "retention_cleanup": "run_retention_cleanup_tick",
    }

    for stage_name, attr_name in stage_attr_map.items():
        override = overrides.get(stage_name)

        async def _stage_stub(
            *_args: object,
            _name: str = stage_name,
            _override: object = override,
        ) -> dict[str, str]:
            executed.append(_name)
            if isinstance(_override, BaseException):
                raise _override
            return {"status": "ok"}

        monkeypatch.setattr(run_pipeline_once, attr_name, _stage_stub)

    return executed, dispose_mock, close_sdk_mock, fake_redis.close


async def test_run_once_returns_zero_when_all_stages_succeed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executed, dispose_mock, close_sdk_mock, redis_close_mock = _patch_runtime(monkeypatch)

    exit_code = await run_pipeline_once.run_once()

    assert exit_code == 0
    assert executed == [
        "discovery",
        "ingest_raw_records",
        "ai_batch",
        "deep_analysis",
        "gmail_reply_sync",
        "dlq_retry",
        "retention_cleanup",
    ]
    dispose_mock.assert_awaited_once()
    close_sdk_mock.assert_awaited_once()
    redis_close_mock.assert_awaited_once()


async def test_run_once_soft_stage_error_returns_zero_and_continues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executed, dispose_mock, close_sdk_mock, redis_close_mock = _patch_runtime(
        monkeypatch,
        stage_overrides={"gmail_reply_sync": RuntimeError("temporary upstream parse glitch")},
    )

    exit_code = await run_pipeline_once.run_once()

    assert exit_code == 0
    assert executed == [
        "discovery",
        "ingest_raw_records",
        "ai_batch",
        "deep_analysis",
        "gmail_reply_sync",
        "dlq_retry",
        "retention_cleanup",
    ]
    dispose_mock.assert_awaited_once()
    close_sdk_mock.assert_awaited_once()
    redis_close_mock.assert_awaited_once()


@pytest.mark.parametrize(
    "exc",
    [
        OperationalError("SELECT 1", {}, Exception("db down")),
        InterfaceError("SELECT 1", {}, Exception("connection closed")),
        RedisConnectionError("redis unreachable"),
        asyncio.TimeoutError("db connect timed out"),
    ],
)
async def test_run_once_infrastructure_error_returns_one(
    monkeypatch: pytest.MonkeyPatch,
    exc: BaseException,
) -> None:
    executed, dispose_mock, close_sdk_mock, redis_close_mock = _patch_runtime(
        monkeypatch,
        stage_overrides={"discovery": exc},
    )

    exit_code = await run_pipeline_once.run_once()

    assert exit_code == 1
    assert "retention_cleanup" in executed
    dispose_mock.assert_awaited_once()
    close_sdk_mock.assert_awaited_once()
    redis_close_mock.assert_awaited_once()
