"""Phase 1 API integration tests using AsyncClient + ASGITransport + seeded SQLite."""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from backend.apps.api.routes import health as health_routes
from backend.db.models import DlqItem
from backend.tests.conftest import TEST_OPERATOR_PASSWORD, TEST_OPERATOR_USERNAME


class TestHealthEndpoints:
    """Verify /health/live and /health/ready behavior and security headers."""

    async def test_health_live_returns_200_with_security_headers(self, client: AsyncClient) -> None:
        resp = await client.get(
            "/api/v1/health/live",
            headers={"X-Correlation-ID": "corr-live-001"},
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["data"]["status"] == "live"
        assert body["data"]["service"] == "api"
        assert "timestamp" in body["data"]
        assert body["meta"]["request_id"] == "corr-live-001"
        assert resp.headers["X-Request-ID"] == "corr-live-001"
        assert resp.headers["X-Correlation-ID"] == "corr-live-001"
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["X-Frame-Options"] == "DENY"
        assert resp.headers["Cache-Control"] == "no-store"

    async def test_health_ready_checks_db_and_redis_cleanly(
        self,
        client: AsyncClient,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _fake_ping(self: object) -> bool:
            return True

        async def _fake_get(self: object, key: str) -> str | None:
            return "2026-12-13T07:40:00+00:00"

        async def _fake_close(self: object) -> None:
            return None

        monkeypatch.setattr(health_routes.RedisClientWrapper, "ping", _fake_ping)
        monkeypatch.setattr(health_routes.RedisClientWrapper, "get", _fake_get)
        monkeypatch.setattr(health_routes.RedisClientWrapper, "close", _fake_close)

        resp = await client.get("/api/v1/health/ready")

        assert resp.status_code == 200
        body = resp.json()
        assert body["data"]["status"] == "ready"
        assert body["data"]["outreach_mode"] == "shadow"
        assert body["data"]["outreach_global_pause"] is True
        assert body["data"]["checks"]["postgresql"]["status"] == "ok"
        assert body["data"]["checks"]["redis"]["status"] == "ok"
        assert body["data"]["checks"]["worker"]["status"] == "ok"
        assert "request_id" in body["meta"]

    async def test_health_ready_returns_503_when_redis_unavailable(
        self,
        client: AsyncClient,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _fake_ping_fail(self: object) -> bool:
            return False

        async def _fake_close(self: object) -> None:
            return None

        monkeypatch.setattr(health_routes.RedisClientWrapper, "ping", _fake_ping_fail)
        monkeypatch.setattr(health_routes.RedisClientWrapper, "close", _fake_close)

        resp = await client.get("/api/v1/health/ready")

        assert resp.status_code == 503
        body = resp.json()
        assert body["error"]["code"] == "SERVICE_UNAVAILABLE"
        assert body["error"]["details"]["checks"]["postgresql"]["status"] == "ok"
        assert body["error"]["details"]["checks"]["redis"]["status"] == "failed"
        assert body["error"]["details"]["checks"]["worker"]["status"] == "stale_or_absent"


class TestAuthAndProtection:
    """Verify /auth/login and fail-closed Bearer protection across Phase 1 routes."""

    async def test_login_wrong_password_returns_401(self, client: AsyncClient) -> None:
        resp = await client.post(
            "/api/v1/auth/login",
            json={"username": TEST_OPERATOR_USERNAME, "password": "wrong-password"},
        )

        assert resp.status_code == 401
        body = resp.json()
        assert body["error"]["code"] == "UNAUTHORIZED"

    async def test_login_valid_returns_200_jwt_and_allows_me(self, client: AsyncClient) -> None:
        resp = await client.post(
            "/api/v1/auth/login",
            json={"username": TEST_OPERATOR_USERNAME, "password": TEST_OPERATOR_PASSWORD},
        )

        assert resp.status_code == 200
        body = resp.json()
        token = body["data"]["access_token"]
        assert isinstance(token, str) and len(token) > 20
        assert body["data"]["token_type"] == "bearer"  # noqa: S105
        assert body["data"]["operator"]["username"] == TEST_OPERATOR_USERNAME
        assert body["data"]["operator"]["outreach_mode"] == "shadow"
        assert body["data"]["operator"]["outreach_global_pause"] is True
        assert body["data"]["operator"]["gmail_mcp_allow_send"] is False

        me_resp = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert me_resp.status_code == 200
        assert me_resp.json()["data"]["username"] == TEST_OPERATOR_USERNAME

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", "/api/v1/auth/me"),
            ("GET", "/api/v1/settings"),
            ("PATCH", "/api/v1/settings"),
            ("GET", "/api/v1/capabilities"),
            ("POST", "/api/v1/capabilities"),
            ("GET", "/api/v1/audit-events"),
            ("GET", "/api/v1/dlq"),
        ],
    )
    async def test_protected_routes_without_token_return_401(
        self,
        client: AsyncClient,
        method: str,
        path: str,
    ) -> None:
        resp = await client.request(method, path)

        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "UNAUTHORIZED"

    async def test_protected_route_with_invalid_bearer_token_returns_401(
        self,
        client: AsyncClient,
    ) -> None:
        resp = await client.get(
            "/api/v1/settings",
            headers={"Authorization": "Bearer not.a.valid.jwt"},
        )

        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "UNAUTHORIZED"


class TestSettingsEndpoints:
    """Verify seeded Shadow defaults and fail-closed settings mutation gates."""

    async def test_get_settings_returns_seeded_shadow_defaults(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
    ) -> None:
        resp = await client.get("/api/v1/settings", headers=auth_headers)

        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["outreach_mode"] == "shadow"
        assert data["gmail_mcp_allow_send"] is False
        assert data["effective_send_enabled"] is False
        assert data["outreach_global_pause"] is True
        assert data["discovery_pause"] is False
        assert data["ai_pause"] is False
        assert data["deep_analysis_daily_quota"] == 20
        assert data["source_default_rate_limit_rpm"] == 10
        assert data["raw_retention_days"] == 30
        assert data["persisted_overrides"]["outreach_mode"] == "shadow"
        assert data["persisted_overrides"]["gmail_allow_send"] is False
        assert data["persisted_overrides"]["outreach_global_pause"] is True

    async def test_patch_settings_blocks_controlled_auto_when_allow_send_false(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
    ) -> None:
        # "auto" (Controlled Auto) fails closed with 403 SEND_BLOCKED while allow_send=False
        resp_auto = await client.patch(
            "/api/v1/settings",
            headers=auth_headers,
            json={
                "outreach_mode": "auto",
                "confirm_high_risk": True,
                "reason": "Attempt enabling controlled auto while send disabled",
            },
        )
        assert resp_auto.status_code == 403
        assert resp_auto.json()["error"]["code"] == "SEND_BLOCKED"

        # "approval" is also blocked while GMAIL_MCP_ALLOW_SEND=False
        resp_approval = await client.patch(
            "/api/v1/settings",
            headers=auth_headers,
            json={
                "outreach_mode": "approval",
                "reason": "Attempt enabling approval mode while send disabled",
            },
        )
        assert resp_approval.status_code == 403
        assert resp_approval.json()["error"]["code"] == "SEND_BLOCKED"

        # Unpausing global outreach is also blocked while Shadow Mode / allow_send=False
        resp_unpause = await client.patch(
            "/api/v1/settings",
            headers=auth_headers,
            json={
                "outreach_global_pause": False,
                "reason": "Attempt unpausing outreach in shadow mode",
            },
        )
        assert resp_unpause.status_code == 403
        assert resp_unpause.json()["error"]["code"] == "SEND_BLOCKED"

        # "CONTROLLED_AUTO" is normalized to "auto" by SettingsPatchRequest and blocked while allow_send=False
        resp_literal = await client.patch(
            "/api/v1/settings",
            headers=auth_headers,
            json={
                "outreach_mode": "CONTROLLED_AUTO",
                "confirm_high_risk": True,
                "reason": "Attempt normalized controlled auto while send disabled",
            },
        )
        assert resp_literal.status_code == 403
        assert resp_literal.json()["error"]["code"] == "SEND_BLOCKED"

        # Invalid mode literal is rejected at schema boundary (422 VALIDATION_ERROR)
        resp_invalid = await client.patch(
            "/api/v1/settings",
            headers=auth_headers,
            json={
                "outreach_mode": "invalid_mode",
                "reason": "Attempt unsupported outreach mode literal",
            },
        )
        assert resp_invalid.status_code == 422
        assert resp_invalid.json()["error"]["code"] == "VALIDATION_ERROR"

        # Verify persisted settings remained fail-closed in Shadow Mode
        verify_resp = await client.get("/api/v1/settings", headers=auth_headers)
        assert verify_resp.status_code == 200
        assert verify_resp.json()["data"]["outreach_mode"] == "shadow"
        assert verify_resp.json()["data"]["outreach_global_pause"] is True
        assert verify_resp.json()["data"]["effective_send_enabled"] is False


class TestCapabilitiesAndAuditAndDlq:
    """Verify capability validation + audit logging and paginated audit/DLQ envelopes."""

    async def test_create_capability_l1_proven_requires_evidence_and_limitations(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
    ) -> None:
        missing_evidence = await client.post(
            "/api/v1/capabilities",
            headers=auth_headers,
            json={
                "service_group": "Automation",
                "capability_name": "Webhook Sync",
                "level": "L1_PROVEN",
                "evidence_description": "",
                "limitations": "Bounded scope only.",
            },
        )
        assert missing_evidence.status_code == 422
        assert missing_evidence.json()["error"]["code"] == "VALIDATION_ERROR"

        missing_limitations = await client.post(
            "/api/v1/capabilities",
            headers=auth_headers,
            json={
                "service_group": "Automation",
                "capability_name": "Webhook Sync",
                "level": "L1_PROVEN",
                "evidence_description": "Delivered 5 production webhook pipelines.",
                "limitations": "   ",
            },
        )
        assert missing_limitations.status_code == 422
        assert missing_limitations.json()["error"]["code"] == "VALIDATION_ERROR"

    async def test_create_capability_valid_returns_201_and_creates_audit_event(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
    ) -> None:
        create_resp = await client.post(
            "/api/v1/capabilities",
            headers={**auth_headers, "X-Correlation-ID": "corr-cap-201"},
            json={
                "service_group": "Backend APIs",
                "capability_name": "FastAPI & PostgreSQL Micro-Services",
                "level": "L1_PROVEN",
                "evidence_description": "Shipped 4 FastAPI + SQLAlchemy production backends.",
                "limitations": "Excludes multi-region active-active clustering.",
                "active": True,
                "version": "v1",
                "reason": "Add verified backend capability",
            },
        )

        assert create_resp.status_code == 201
        cap_data = create_resp.json()["data"]
        assert cap_data["service_group"] == "Backend APIs"
        assert cap_data["capability_name"] == "FastAPI & PostgreSQL Micro-Services"
        assert cap_data["level"] == "L1_PROVEN"
        assert cap_data["active"] is True
        assert cap_data["version"] == "v1"
        created_id = cap_data["id"]

        audit_resp = await client.get(
            "/api/v1/audit-events",
            headers=auth_headers,
            params={"entity_type": "capability", "entity_id": created_id},
        )
        assert audit_resp.status_code == 200
        audit_body = audit_resp.json()
        assert len(audit_body["data"]) == 1
        event = audit_body["data"][0]
        assert event["action"] == "CREATE_CAPABILITY"
        assert event["actor_type"] == "OPERATOR"
        assert event["actor_id"] == TEST_OPERATOR_USERNAME
        assert event["entity_type"] == "capability"
        assert event["entity_id"] == created_id
        assert event["reason"] == "Add verified backend capability"
        assert event["correlation_id"] == "corr-cap-201"
        assert event["after_json"]["capability_name"] == "FastAPI & PostgreSQL Micro-Services"

    async def test_audit_events_and_dlq_return_paginated_envelopes(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
        db_session: AsyncSession,
    ) -> None:
        # Trigger an audited capability creation so audit_events has >= 1 row
        cap_resp = await client.post(
            "/api/v1/capabilities",
            headers=auth_headers,
            json={
                "service_group": "Web Apps",
                "capability_name": "Next.js Dashboard Maintenance",
                "level": "L1_PROVEN",
                "evidence_description": "Maintained 3 Next.js TypeScript dashboards.",
                "limitations": "Short-term engagements only.",
            },
        )
        assert cap_resp.status_code == 201

        # Seed two DlqItem rows directly to verify pagination metadata and serialization
        db_session.add_all(
            [
                DlqItem(
                    queue_name="default",
                    task_name="analyze_job_batch",
                    entity_type="job",
                    entity_id="job-001",
                    idempotency_key="dlq-idem-1",
                    payload_json={"job_id": "job-001", "api_key": "should-redact-if-present"},
                    error_code="GEMINI_TIMEOUT",
                    error_message="Gemini batch timed out after 3 retries",
                    retry_count=3,
                    status="PENDING",
                    correlation_id="corr-dlq-1",
                ),
                DlqItem(
                    queue_name="default",
                    task_name="scan_source",
                    entity_type="source",
                    entity_id="src-002",
                    idempotency_key="dlq-idem-2",
                    payload_json={"source_id": "src-002"},
                    error_code="HTTP_502",
                    error_message="Upstream feed 502",
                    retry_count=2,
                    status="DISCARDED",
                    correlation_id="corr-dlq-2",
                ),
            ]
        )
        await db_session.commit()

        audit_resp = await client.get(
            "/api/v1/audit-events",
            headers=auth_headers,
            params={"page": 1, "page_size": 10},
        )
        assert audit_resp.status_code == 200
        audit_body = audit_resp.json()
        assert isinstance(audit_body["data"], list)
        assert len(audit_body["data"]) == 1
        assert audit_body["meta"]["page"] == 1
        assert audit_body["meta"]["page_size"] == 10
        assert audit_body["meta"]["total"] == 1
        assert audit_body["meta"]["total_pages"] == 1
        assert audit_body["meta"]["request_id"]

        dlq_resp = await client.get(
            "/api/v1/dlq",
            headers=auth_headers,
            params={"page": 1, "page_size": 1},
        )
        assert dlq_resp.status_code == 200
        dlq_body = dlq_resp.json()
        assert isinstance(dlq_body["data"], list)
        assert len(dlq_body["data"]) == 1
        assert dlq_body["data"][0]["status"] in {"PENDING", "DISCARDED"}
        assert dlq_body["meta"]["page"] == 1
        assert dlq_body["meta"]["page_size"] == 1
        assert dlq_body["meta"]["total"] == 2
        assert dlq_body["meta"]["total_pages"] == 2
        assert dlq_body["meta"]["request_id"]
