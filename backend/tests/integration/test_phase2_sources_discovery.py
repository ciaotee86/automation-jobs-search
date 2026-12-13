"""Phase 2 integration tests for Source Registry policy gates, Upwork block, SSRF, and discovery."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings
from backend.core.errors import RateLimitError
from backend.db.models import RawRecord, Source, SourceRun
from backend.db.models.enums import AccessMethod, PolicyStatus, SourceHealthStatus, SourceType
from backend.integrations.source_adapters import ssrf
from backend.integrations.source_adapters.mock_fixture import MockFixtureAdapter
from backend.integrations.source_adapters.ssrf import SSRFBlockedError, validate_outbound_url
from backend.modules.discovery.rate_limiter import SourceRateLimiter
from backend.modules.discovery.runner import DiscoveryRunner
from backend.modules.queueing.redis_client import RedisClientWrapper


class _FailingRedisWrapper(RedisClientWrapper):
    """Redis wrapper double that raises RedisConnectionError to exercise memory fallback."""

    def __init__(self) -> None:
        super().__init__(redis_url="redis://localhost:6379/15")

    async def incr_with_ttl(self, key: str, ttl_seconds: int) -> int:
        raise RedisConnectionError("Simulated Redis outage")


@pytest.fixture
def _stub_public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve public hostnames deterministically without hitting external DNS."""
    monkeypatch.setattr(ssrf, "_default_dns_resolver", lambda hostname: ["93.184.216.34"])


class TestSourcePolicyAndUpworkGate:
    """Verify fail-closed source compliance states and permanent Upwork exclusion."""

    async def test_unapproved_sources_cannot_be_enabled_or_scanned(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
        _stub_public_dns: None,
    ) -> None:
        create_resp = await client.post(
            "/api/v1/sources",
            headers=auth_headers,
            json={
                "name": "Trusted Board Alpha",
                "source_type": "JOB_BOARD",
                "base_url": "https://jobs.example.org/feed",
                "access_method": "RSS",
                "scan_interval_seconds": 3600,
            },
        )
        assert create_resp.status_code == 201
        source_data = create_resp.json()["data"]
        source_id = source_data["id"]
        assert source_data["policy_status"] == "PENDING_REVIEW"
        assert source_data["enabled"] is False

        # PENDING_REVIEW cannot be enabled or scanned
        enable_pending = await client.patch(
            f"/api/v1/sources/{source_id}",
            headers=auth_headers,
            json={"enabled": True, "reason": "Attempt enable before review"},
        )
        assert enable_pending.status_code == 403
        assert enable_pending.json()["error"]["code"] == "POLICY_VIOLATION"

        scan_pending = await client.post(
            f"/api/v1/sources/{source_id}/scan",
            headers=auth_headers,
        )
        assert scan_pending.status_code == 403
        assert scan_pending.json()["error"]["code"] == "POLICY_VIOLATION"

        # Approve with evidence URL
        approve_resp = await client.post(
            f"/api/v1/sources/{source_id}/approve",
            headers=auth_headers,
            json={
                "policy_evidence_url": "https://jobs.example.org/terms",
                "reason": "Public RSS feed permitted by ToS",
                "enable": True,
            },
        )
        assert approve_resp.status_code == 200
        assert approve_resp.json()["data"]["policy_status"] == "APPROVED"
        assert approve_resp.json()["data"]["enabled"] is True

        # Transition to REVIEW_DUE -> fail-closed (enabled=False) and scan/enable blocked
        review_due_resp = await client.post(
            f"/api/v1/sources/{source_id}/review-due",
            headers=auth_headers,
            json={"reason": "Annual ToS re-verification required"},
        )
        assert review_due_resp.status_code == 200
        assert review_due_resp.json()["data"]["policy_status"] == "REVIEW_DUE"
        assert review_due_resp.json()["data"]["enabled"] is False

        enable_review_due = await client.patch(
            f"/api/v1/sources/{source_id}",
            headers=auth_headers,
            json={"enabled": True, "reason": "Try re-enable while REVIEW_DUE"},
        )
        assert enable_review_due.status_code == 403
        assert enable_review_due.json()["error"]["code"] == "POLICY_VIOLATION"

        scan_review_due = await client.post(
            f"/api/v1/sources/{source_id}/scan",
            headers=auth_headers,
        )
        assert scan_review_due.status_code == 403
        assert scan_review_due.json()["error"]["code"] == "POLICY_VIOLATION"

        # Transition to BLOCKED -> enable, approve, and scan all return 403
        block_resp = await client.post(
            f"/api/v1/sources/{source_id}/block",
            headers=auth_headers,
            json={"reason": "Policy changed to disallow automated ingestion"},
        )
        assert block_resp.status_code == 200
        assert block_resp.json()["data"]["policy_status"] == "BLOCKED"
        assert block_resp.json()["data"]["enabled"] is False

        for method, path, payload in (
            ("PATCH", f"/api/v1/sources/{source_id}", {"enabled": True, "reason": "Override block"}),
            (
                "POST",
                f"/api/v1/sources/{source_id}/approve",
                {"policy_evidence_url": "https://jobs.example.org/terms", "reason": "Re-approve"},
            ),
            ("POST", f"/api/v1/sources/{source_id}/scan", None),
        ):
            resp = await client.request(method, path, headers=auth_headers, json=payload)
            assert resp.status_code == 403
            assert resp.json()["error"]["code"] == "POLICY_VIOLATION"

    @pytest.mark.parametrize(
        ("source_name", "base_url"),
        [
            ("Upwork Marketplace Feed", "https://feeds.example.org/custom"),
            ("Marketplace RSS", "https://www.upwork.com/ab/feed/jobs/rss"),
            ("Subdomain Feed", "https://api.upwork.com/v2/jobs"),
        ],
    )
    async def test_upwork_domain_or_name_is_permanently_blocked(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
        _stub_public_dns: None,
        source_name: str,
        base_url: str,
    ) -> None:
        create_resp = await client.post(
            "/api/v1/sources",
            headers=auth_headers,
            json={
                "name": source_name,
                "source_type": "MARKETPLACE",
                "base_url": base_url,
                "access_method": "OFFICIAL_API",
            },
        )
        assert create_resp.status_code == 201
        created = create_resp.json()["data"]
        source_id = created["id"]
        assert created["policy_status"] == "BLOCKED"
        assert created["enabled"] is False

        approve_resp = await client.post(
            f"/api/v1/sources/{source_id}/approve",
            headers=auth_headers,
            json={
                "policy_evidence_url": "https://example.org/tos",
                "reason": "Attempt Upwork approval",
                "enable": True,
            },
        )
        assert approve_resp.status_code == 403
        assert approve_resp.json()["error"]["code"] == "POLICY_VIOLATION"

        scan_resp = await client.post(
            f"/api/v1/sources/{source_id}/scan",
            headers=auth_headers,
        )
        assert scan_resp.status_code == 403
        assert scan_resp.json()["error"]["code"] == "POLICY_VIOLATION"


class TestSSRFProtection:
    """Verify SSRF validator blocks loopback, metadata, RFC1918, file://, and private DNS."""

    @pytest.mark.parametrize(
        "blocked_url",
        [
            "http://127.0.0.1",
            "http://127.0.0.1:8080/jobs",
            "http://169.254.169.254",
            "http://169.254.169.254/latest/meta-data/iam/security-credentials/",
            "http://10.0.0.5",
            "http://10.0.0.5/internal-api",
            "file:///etc/passwd",
            "http://localhost/admin",
            "https://metadata.google.internal/computeMetadata/v1/",
        ],
    )
    def test_ssrf_validator_blocks_disallowed_urls_and_schemes(self, blocked_url: str) -> None:
        with pytest.raises(SSRFBlockedError) as exc_info:
            validate_outbound_url(blocked_url)
        assert exc_info.value.code == "SSRF_BLOCKED"
        assert exc_info.value.status_code == 403

    @pytest.mark.parametrize(
        "resolved_ips",
        [
            ["127.0.0.1"],
            ["10.0.0.5"],
            ["169.254.169.254"],
            ["192.168.1.50"],
            ["::1"],
        ],
    )
    def test_ssrf_validator_blocks_dns_resolving_to_private_ip(
        self,
        resolved_ips: list[str],
    ) -> None:
        with pytest.raises(SSRFBlockedError) as exc_info:
            validate_outbound_url(
                "https://rebind-test.example.org/jobs.json",
                resolver=lambda _host: resolved_ips,
            )
        assert exc_info.value.code == "SSRF_BLOCKED"

    def test_ssrf_validator_allows_public_ip_dns_target(self) -> None:
        validated = validate_outbound_url(
            "https://public-board.example.org/jobs",
            resolver=lambda _host: ["93.184.216.34"],
        )
        assert validated == "https://public-board.example.org/jobs"

    @pytest.mark.parametrize(
        "bad_url",
        [
            "http://127.0.0.1/jobs",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5/feed",
            "file:///etc/passwd",
        ],
    )
    async def test_api_rejects_ssrf_urls_on_source_registration(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
        bad_url: str,
    ) -> None:
        resp = await client.post(
            "/api/v1/sources",
            headers=auth_headers,
            json={
                "name": "SSRF Probe Source",
                "source_type": "JOB_BOARD",
                "base_url": bad_url,
                "access_method": "PUBLIC_WEB",
            },
        )
        assert resp.status_code == 403
        assert resp.json()["error"]["code"] == "SSRF_BLOCKED"

    async def test_api_rejects_source_whose_dns_resolves_to_private_ip(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(ssrf, "_default_dns_resolver", lambda _host: ["10.0.0.5"])

        resp = await client.post(
            "/api/v1/sources",
            headers=auth_headers,
            json={
                "name": "Internal DNS Source",
                "source_type": "COMPANY_SITE",
                "base_url": "https://corp-internal.example.org/careers",
                "access_method": "PUBLIC_WEB",
            },
        )
        assert resp.status_code == 403
        assert resp.json()["error"]["code"] == "SSRF_BLOCKED"


class TestMockFixtureDiscoveryAndRateLimiter:
    """Verify deterministic pagination, rate-limit backoff/throttling, and partial-error retention."""

    async def test_mock_fixture_adapter_deterministic_pagination_and_partial_errors(
        self,
        _stub_public_dns: None,
    ) -> None:
        fixtures: list[dict[str, Any]] = [
            {
                "id": f"item-{idx}",
                "url": f"https://fixtures.example.com/jobs/item-{idx}",
                "title": f"Freelance Python API Task #{idx}",
                "description": "Remote contract project.",
                "location": "United States",
                "published_at": f"2026-12-0{idx}T10:00:00Z",
            }
            for idx in range(1, 6)
        ]
        adapter = MockFixtureAdapter(items=fixtures, rate_limit_rpm=10)

        page1 = await adapter.fetch_page(cursor=None, limit=2)
        assert [item.source_key for item in page1.items] == ["item-1", "item-2"]
        assert page1.has_more is True
        assert page1.next_cursor == "2"
        assert page1.errors == []

        page2 = await adapter.fetch_page(cursor=page1.next_cursor, limit=2)
        assert [item.source_key for item in page2.items] == ["item-3", "item-4"]
        assert page2.has_more is True
        assert page2.next_cursor == "4"

        page3 = await adapter.fetch_page(cursor=page2.next_cursor, limit=2)
        assert [item.source_key for item in page3.items] == ["item-5"]
        assert page3.has_more is False
        assert page3.next_cursor is None

        # Partial error mode + item-level error preserves valid items
        mixed_fixtures = [
            fixtures[0],
            {"id": "bad-item", "simulate_error": True, "error_message": "Corrupt HTML node"},
            fixtures[1],
        ]
        partial_adapter = MockFixtureAdapter(items=mixed_fixtures, partial_error_mode=True)
        partial_page = await partial_adapter.fetch_page(limit=10)
        assert [item.source_key for item in partial_page.items] == ["item-1", "item-2"]
        assert len(partial_page.errors) == 1
        assert partial_page.errors[0].item_key == "bad-item"
        assert partial_page.errors[0].error_code == "ITEM_NORMALIZE_ERROR"

    def test_rate_limiter_backoff_computation_respects_bounds_and_retry_after(self) -> None:
        assert SourceRateLimiter.compute_backoff_seconds(0, base_seconds=2.0, max_seconds=60.0) == 2.0
        assert SourceRateLimiter.compute_backoff_seconds(1, base_seconds=2.0, max_seconds=60.0) == 4.0
        assert SourceRateLimiter.compute_backoff_seconds(3, base_seconds=2.0, max_seconds=60.0) == 16.0
        assert SourceRateLimiter.compute_backoff_seconds(10, base_seconds=2.0, max_seconds=60.0) == 60.0
        assert (
            SourceRateLimiter.compute_backoff_seconds(
                0, base_seconds=2.0, max_seconds=60.0, retry_after=45.0
            )
            == 45.0
        )

    async def test_rate_limiter_throttles_when_rpm_exceeded(self) -> None:
        limiter = SourceRateLimiter(redis_wrapper=_FailingRedisWrapper())
        src_id = uuid.uuid4()

        d1 = await limiter.check_and_consume(src_id, rpm_limit=2, window_seconds=60)
        d2 = await limiter.check_and_consume(src_id, rpm_limit=2, window_seconds=60)
        d3 = await limiter.check_and_consume(src_id, rpm_limit=2, window_seconds=60)

        assert d1.allowed is True and d1.remaining == 1 and d1.backend == "memory"
        assert d2.allowed is True and d2.remaining == 0 and d2.backend == "memory"
        assert d3.allowed is False and d3.remaining == 0 and d3.reset_after_seconds >= 1

        with pytest.raises(RateLimitError) as exc_info:
            await limiter.acquire_or_raise(src_id, rpm_limit=2, window_seconds=60)
        assert exc_info.value.status_code == 429

    async def test_discovery_runner_persists_valid_items_when_partial_errors_or_rate_limit_occur(
        self,
        db_session: AsyncSession,
        test_settings: Settings,
        _stub_public_dns: None,
    ) -> None:
        source = Source(
            name="Approved Fixture Feed",
            source_type=SourceType.JOB_BOARD,
            base_url="https://fixtures.example.com/jobs",
            access_method=AccessMethod.MANUAL_IMPORT,
            policy_status=PolicyStatus.APPROVED,
            policy_evidence_url="https://fixtures.example.com/tos",
            policy_reviewed_by="operator",
            enabled=True,
            scan_interval_seconds=3600,
            rate_limit_rpm=10,
            health_status=SourceHealthStatus.HEALTHY,
            config_json={"adapter": "mock_fixture"},
        )
        db_session.add(source)
        await db_session.flush()

        adapter = MockFixtureAdapter(
            source_id=source.id,
            base_url=source.base_url,
            items=[
                {
                    "id": "valid-001",
                    "url": "https://fixtures.example.com/jobs/valid-001",
                    "title": "FastAPI Integration Contract",
                    "description": "Short-term remote API task.",
                    "location": "United States",
                },
                {
                    "id": "broken-002",
                    "simulate_error": True,
                    "error_message": "Broken source record",
                },
                {
                    "id": "valid-003",
                    "url": "https://fixtures.example.com/jobs/valid-003",
                    "title": "PostgreSQL Schema Tuning",
                    "description": "Freelance database optimization.",
                    "location": "Canada",
                },
            ],
        )

        limiter = SourceRateLimiter(redis_wrapper=_FailingRedisWrapper())
        runner = DiscoveryRunner(rate_limiter=limiter, settings=test_settings)
        summary = await runner.run_source(
            db_session,
            source,
            adapter,
            page_limit=10,
            max_pages=2,
            discovery_paused=False,
        )

        assert summary.status == "PARTIAL_SUCCESS"
        assert summary.records_seen == 2
        assert summary.records_created == 2
        assert len(summary.errors) == 1
        assert summary.errors[0]["item_key"] == "broken-002"
        assert source.health_status == SourceHealthStatus.DEGRADED

        raw_rows = (
            await db_session.execute(select(RawRecord).where(RawRecord.source_id == source.id))
        ).scalars().all()
        assert {row.external_id for row in raw_rows} == {"valid-001", "valid-003"}

        # Verify rate-limit cutoff on page 2 keeps page 1 records
        source_rl = Source(
            name="Rate Limited Feed",
            source_type=SourceType.JOB_BOARD,
            base_url="https://fixtures.example.com/rl",
            access_method=AccessMethod.MANUAL_IMPORT,
            policy_status=PolicyStatus.APPROVED,
            policy_evidence_url="https://fixtures.example.com/tos",
            policy_reviewed_by="operator",
            enabled=True,
            scan_interval_seconds=3600,
            rate_limit_rpm=1,
            health_status=SourceHealthStatus.HEALTHY,
            config_json={"adapter": "mock_fixture"},
        )
        db_session.add(source_rl)
        await db_session.flush()

        paged_adapter = MockFixtureAdapter(
            source_id=source_rl.id,
            base_url=source_rl.base_url,
            items=[
                {
                    "id": "rl-1",
                    "url": "https://fixtures.example.com/jobs/rl-1",
                    "title": "Backend Task 1",
                    "description": "Remote freelance contract.",
                },
                {
                    "id": "rl-2",
                    "url": "https://fixtures.example.com/jobs/rl-2",
                    "title": "Backend Task 2",
                    "description": "Remote freelance contract.",
                },
            ],
        )
        rl_summary = await runner.run_source(
            db_session,
            source_rl,
            paged_adapter,
            page_limit=1,
            max_pages=2,
            discovery_paused=False,
        )
        assert rl_summary.status == "PARTIAL_SUCCESS"
        assert rl_summary.pages_fetched == 1
        assert rl_summary.records_created == 1
        assert any(err["error_code"] == "RATE_LIMITED" for err in rl_summary.errors)

        run_row = await db_session.get(SourceRun, rl_summary.source_run_id)
        assert run_row is not None
        assert run_row.status == "PARTIAL_SUCCESS"
        assert run_row.error_code == "RATE_LIMITED"
