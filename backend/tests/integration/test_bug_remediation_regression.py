"""Comprehensive deterministic regression tests for BUG-02..BUG-11 and GAP-01/03/04."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from backend.apps.api.routes import auth as auth_routes
from backend.apps.api.routes import health as health_routes
from backend.apps.worker import main as worker_main
from backend.apps.worker.main import (
    WorkerSettings,
    run_ai_batch_tick,
    run_deep_analysis_tick,
    run_discovery_tick,
)
from backend.core import security as security_mod
from backend.core.config import Settings
from backend.core.errors import ConflictError
from backend.core.security import LoginRateLimiter
from backend.db.models import (
    AuditEvent,
    Capability,
    DlqItem,
    Job,
    JobAnalysis,
    JobEvidence,
    JobScore,
    PriorityQueueItem,
    RawRecord,
    Source,
    SourceRun,
)
from backend.db.models.enums import (
    AccessMethod,
    AnalysisKind,
    BudgetStatus,
    CapabilityLevel,
    DemandType,
    Disposition,
    EngagementType,
    HiringStatus,
    JobLifecycleStatus,
    PolicyStatus,
    RemoteStatus,
    SourceHealthStatus,
    SourceType,
)
from backend.db.session import get_session_factory
from backend.integrations.gemini import client as gemini_client_mod
from backend.integrations.gemini.client import (
    GeminiRequest,
    GoogleGenAIClient,
    MockGeminiClient,
    aclose_cached_sdk_clients,
)
from backend.integrations.gemini.pool import QuotaRotatingGeminiClient
from backend.integrations.source_adapters import ssrf
from backend.integrations.source_adapters.base import (
    AdapterItemDTO,
    FetchPageResult,
    RateLimitState,
    SourceAdapter,
    SourceHealthCheckResult,
)
from backend.integrations.source_adapters.mock_fixture import MockFixtureAdapter
from backend.integrations.source_adapters.registry import build_adapter_for_source
from backend.integrations.source_adapters.remoteok import RemoteOKAdapter
from backend.integrations.source_adapters.remotive import RemotiveAdapter
from backend.integrations.source_adapters.ssrf import SSRFBlockedError
from backend.modules.analysis.schemas import OUTPUT_SCHEMA_VERSION
from backend.modules.contacts import validator as contact_validator
from backend.modules.discovery.runner import DiscoveryRunner
from backend.modules.qualification.service import QualificationService
from backend.modules.queueing import redis_client as redis_client_mod
from backend.modules.queueing.priority_queue import PriorityQueueService


class _InMemoryRedisWrapper:
    """Deterministic async Redis double supporting set_nx_ex / get / set / delete / incr_with_ttl."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.counters: dict[str, int] = {}

    async def set_nx_ex(self, key: str, value: str, ttl_seconds: int) -> bool:
        if key in self.store:
            return False
        self.store[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def set(self, key: str, value: str, *, ex: int | None = None, nx: bool = False) -> bool:
        if nx and key in self.store:
            return False
        self.store[key] = value
        return True

    async def delete(self, key: str) -> int:
        return 1 if self.store.pop(key, None) is not None else 0

    async def incr_with_ttl(self, key: str, ttl_seconds: int) -> int:
        next_val = self.counters.get(key, 0) + 1
        self.counters[key] = next_val
        return next_val


class _FailingRedisWrapper:
    """Fast-failing Redis double to keep tests offline and deterministic."""

    async def set_nx_ex(self, key: str, value: str, ttl_seconds: int) -> bool:
        raise ConnectionError("Simulated offline Redis")

    async def get(self, key: str) -> str | None:
        raise ConnectionError("Simulated offline Redis")

    async def set(self, key: str, value: str, *, ex: int | None = None, nx: bool = False) -> bool:
        raise ConnectionError("Simulated offline Redis")

    async def delete(self, key: str) -> int:
        raise ConnectionError("Simulated offline Redis")

    async def incr_with_ttl(self, key: str, ttl_seconds: int) -> int:
        raise ConnectionError("Simulated offline Redis")


@pytest.fixture
def _stub_public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub DNS and MX resolution so no live network lookups occur."""
    monkeypatch.setattr(ssrf, "_default_dns_resolver", lambda _host: ["93.184.216.34"])
    monkeypatch.setattr(contact_validator, "default_mx_resolver", lambda dom: [f"mx.{dom}"])


def _extract_batch_job_ids(user_content: str) -> list[str]:
    """Parse job_id strings out of wrapped untrusted batch JSON payload."""
    start = user_content.find("{")
    end = user_content.rfind("}")
    assert start != -1 and end > start
    payload = json.loads(user_content[start : end + 1])
    return [str(entry["job_id"]) for entry in payload["jobs"]]


def _make_batch_result_item(job_id: str, capability_id: str) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "demand_type": "active",
        "required_skills": [{"name": "FastAPI", "importance": "required", "evidence_ids": []}],
        "deliverables": ["Async backend API service"],
        "engagement_type": "freelance",
        "remote_status": "remote",
        "duration": {"min_days": 14, "max_days": 30, "confidence": 0.9},
        "budget": {"status": "known", "min": 3000, "max": 5000, "currency": "USD"},
        "capability_matches": [
            {
                "capability_id": capability_id,
                "fit": "strong",
                "reason": "Direct L1 proven backend fit.",
            }
        ],
        "risks": [],
        "missing_information": [],
        "confidence": 0.91,
        "evidence_ids": [],
    }


def _make_source(
    *,
    name: str,
    base_url: str,
    access_method: AccessMethod = AccessMethod.MANUAL_IMPORT,
    enabled: bool = True,
    health_status: SourceHealthStatus = SourceHealthStatus.HEALTHY,
    consecutive_failures: int = 0,
    config_json: dict[str, Any] | None = None,
) -> Source:
    return Source(
        name=name,
        source_type=SourceType.JOB_BOARD,
        base_url=base_url,
        access_method=access_method,
        policy_status=PolicyStatus.APPROVED,
        policy_evidence_url="https://example.org/terms",
        policy_reviewed_by="operator",
        enabled=enabled,
        scan_interval_seconds=3600,
        health_status=health_status,
        consecutive_failures=consecutive_failures,
        config_json=config_json or {},
    )


def _make_job(
    source_id: uuid.UUID,
    *,
    idx: int,
    lifecycle_status: JobLifecycleStatus = JobLifecycleStatus.PREFILTERED,
    created_at: datetime | None = None,
) -> Job:
    return Job(
        primary_source_id=source_id,
        external_id=f"reg-job-{idx}-{uuid.uuid4().hex[:6]}",
        canonical_url=f"https://jobs.example.org/posting/{idx}-{uuid.uuid4().hex[:6]}",
        title=f"Remote FastAPI Freelance Engineer #{idx}",
        description=(
            "Freelance remote contract building FastAPI services and PostgreSQL pipelines. "
            "Budget $3500 USD. Contact hiring@acme-reg.example."
        ),
        demand_type=DemandType.ACTIVE,
        country_code="US",
        location_text="United States",
        remote_status=RemoteStatus.REMOTE,
        engagement_type=EngagementType.FREELANCE,
        budget_status=BudgetStatus.KNOWN,
        budget_min=Decimal("3000.00"),
        budget_max=Decimal("5000.00"),
        budget_currency="USD",
        hiring_status=HiringStatus.OPEN,
        availability_confidence=Decimal("0.920"),
        lifecycle_status=lifecycle_status,
        dedupe_fingerprint=f"fp-reg-{idx}-{uuid.uuid4()}",
        created_at=created_at or datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------------
# 1. BUG-02 & BUG-11: WorkerSettings.job_timeout, chunked commits, ai_batch_max_jobs
# ---------------------------------------------------------------------------


class TestBug02And11AiBatchWorker:
    """Verify WorkerSettings timeout, chunked DB commits, and ai_batch_max_jobs cap."""

    def test_worker_settings_job_timeout_is_900(self) -> None:
        assert WorkerSettings.job_timeout == 900

    async def test_ai_batch_tick_commits_first_chunk_before_second_chunk_fails(
        self,
        db_session: AsyncSession,
        test_settings: Settings,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        source = _make_source(name="BUG02 Source", base_url="https://bug02.example.org/jobs")
        db_session.add(source)
        await db_session.flush()

        base_ts = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
        jobs = [
            _make_job(
                source.id,
                idx=i,
                lifecycle_status=JobLifecycleStatus.PREFILTERED,
                created_at=base_ts + timedelta(minutes=i),
            )
            for i in range(7)
        ]
        db_session.add_all(jobs)
        await db_session.commit()

        cap = (
            await db_session.execute(
                select(Capability)
                .where(
                    Capability.active.is_(True),
                    Capability.level == CapabilityLevel.L1_PROVEN,
                )
                .limit(1)
            )
        ).scalar_one()
        cap_id = str(cap.id)

        chunk1_ids = [j.id for j in jobs[:5]]
        chunk2_ids = {j.id for j in jobs[5:]}

        def _batch_handler(request: GeminiRequest) -> dict[str, Any]:
            requested_ids = _extract_batch_job_ids(request.user_content)
            return {
                "schema_version": OUTPUT_SCHEMA_VERSION,
                "results": [_make_batch_result_item(jid, cap_id) for jid in requested_ids],
            }

        mock_client = MockGeminiClient(handler=_batch_handler)
        monkeypatch.setattr(worker_main, "GoogleGenAIClient", lambda settings=None: mock_client)

        real_score_job = QualificationService.score_job

        async def _fail_on_chunk2_score(
            session: AsyncSession,
            job_or_id: Job | uuid.UUID,
            **kwargs: Any,
        ) -> JobScore:
            target_id = job_or_id.id if isinstance(job_or_id, Job) else job_or_id
            if target_id in chunk2_ids:
                raise RuntimeError("Simulated chunk-2 scoring crash")
            return await real_score_job(session, job_or_id, **kwargs)

        monkeypatch.setattr(worker_main.QualificationService, "score_job", _fail_on_chunk2_score)

        worker_settings = test_settings.model_copy(
            update={
                "gemini_api_key": "test-gemini-bug02-key-0001",
                "ai_batch_max_jobs": 10,
            }
        )

        with pytest.raises(RuntimeError, match="Simulated chunk-2 scoring crash"):
            await run_ai_batch_tick({"settings": worker_settings})

        factory = get_session_factory()
        async with factory() as verify_session:
            for jid in chunk1_ids:
                job_row = await verify_session.get(Job, jid)
                assert job_row is not None
                assert job_row.lifecycle_status == JobLifecycleStatus.QUALIFIED

                analysis_row = (
                    await verify_session.execute(
                        select(JobAnalysis).where(
                            JobAnalysis.job_id == jid,
                            JobAnalysis.analysis_kind == AnalysisKind.INITIAL_BATCH,
                        )
                    )
                ).scalar_one_or_none()
                assert analysis_row is not None
                assert analysis_row.status == "COMPLETED"

                score_row = (
                    await verify_session.execute(
                        select(JobScore).where(JobScore.job_id == jid)
                    )
                ).scalar_one_or_none()
                assert score_row is not None
                assert score_row.disposition in {Disposition.PRIORITY, Disposition.REVIEW}

                pq_row = (
                    await verify_session.execute(
                        select(PriorityQueueItem).where(PriorityQueueItem.job_id == jid)
                    )
                ).scalar_one_or_none()
                assert pq_row is not None
                assert pq_row.status == "QUEUED"

            # Chunk 2 was rolled back when chunk 2 failed
            for jid in chunk2_ids:
                job_row = await verify_session.get(Job, jid)
                assert job_row is not None
                assert job_row.lifecycle_status == JobLifecycleStatus.PREFILTERED
                score_row = (
                    await verify_session.execute(
                        select(JobScore).where(JobScore.job_id == jid)
                    )
                ).scalar_one_or_none()
                assert score_row is None

    async def test_ai_batch_tick_respects_ai_batch_max_jobs_limit(
        self,
        db_session: AsyncSession,
        test_settings: Settings,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        source = _make_source(name="BUG11 Source", base_url="https://bug11.example.org/jobs")
        db_session.add(source)
        await db_session.flush()

        base_ts = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
        jobs = [
            _make_job(
                source.id,
                idx=i,
                lifecycle_status=JobLifecycleStatus.PREFILTERED,
                created_at=base_ts + timedelta(minutes=i),
            )
            for i in range(6)
        ]
        db_session.add_all(jobs)
        await db_session.commit()

        cap = (
            await db_session.execute(
                select(Capability)
                .where(
                    Capability.active.is_(True),
                    Capability.level == CapabilityLevel.L1_PROVEN,
                )
                .limit(1)
            )
        ).scalar_one()
        cap_id = str(cap.id)

        mock_client = MockGeminiClient(
            handler=lambda req: {
                "schema_version": OUTPUT_SCHEMA_VERSION,
                "results": [
                    _make_batch_result_item(jid, cap_id)
                    for jid in _extract_batch_job_ids(req.user_content)
                ],
            }
        )
        monkeypatch.setattr(worker_main, "GoogleGenAIClient", lambda settings=None: mock_client)

        worker_settings = test_settings.model_copy(
            update={
                "gemini_api_key": "test-gemini-bug11-key-0001",
                "ai_batch_max_jobs": 3,
            }
        )
        res = await run_ai_batch_tick({"settings": worker_settings})
        assert res == {"status": "ok", "succeeded": 3, "ai_failed": 0}

        factory = get_session_factory()
        async with factory() as verify_session:
            for job in jobs[:3]:
                refreshed = await verify_session.get(Job, job.id)
                assert refreshed is not None
                assert refreshed.lifecycle_status in {
                    JobLifecycleStatus.ANALYZED,
                    JobLifecycleStatus.QUALIFIED,
                }
            for job in jobs[3:]:
                refreshed = await verify_session.get(Job, job.id)
                assert refreshed is not None
                assert refreshed.lifecycle_status == JobLifecycleStatus.PREFILTERED


# ---------------------------------------------------------------------------
# 2. BUG-03: override_disposition auto-enqueue & deep analysis commit isolation
# ---------------------------------------------------------------------------


class TestBug03OverrideEnqueueAndDeepAnalysisCommit:
    """Verify disposition override auto-enqueues and deep analysis commits per item."""

    async def test_override_disposition_enqueues_and_allocate_commits(
        self,
        db_session: AsyncSession,
        test_settings: Settings,
    ) -> None:
        source = _make_source(name="BUG03 Queue Source", base_url="https://bug03q.example.org/jobs")
        db_session.add(source)
        await db_session.flush()

        analyzed_job = _make_job(source.id, idx=1, lifecycle_status=JobLifecycleStatus.ANALYZED)
        rejected_job = _make_job(source.id, idx=2, lifecycle_status=JobLifecycleStatus.REJECTED)
        db_session.add_all([analyzed_job, rejected_job])
        await db_session.commit()

        await QualificationService.override_disposition(
            db_session,
            analyzed_job.id,
            disposition=Disposition.PRIORITY,
            reason="Operator promoted analyzed job to PRIORITY",
            actor_id="operator",
            commit=True,
        )
        await QualificationService.override_disposition(
            db_session,
            rejected_job.id,
            disposition=Disposition.REVIEW,
            reason="Operator rescued rejected job for REVIEW",
            actor_id="operator",
            commit=True,
        )

        factory = get_session_factory()
        async with factory() as alloc_session:
            for jid in (analyzed_job.id, rejected_job.id):
                job_row = await alloc_session.get(Job, jid)
                assert job_row is not None
                assert job_row.lifecycle_status == JobLifecycleStatus.QUALIFIED

                pq_row = (
                    await alloc_session.execute(
                        select(PriorityQueueItem).where(PriorityQueueItem.job_id == jid)
                    )
                ).scalar_one_or_none()
                assert pq_row is not None
                assert pq_row.status == "QUEUED"

            allocated = await PriorityQueueService.allocate_daily_deep_analysis(
                alloc_session,
                settings=test_settings,
                actor_id="test_bug03_allocator",
                commit=True,
            )
            assert len(allocated) == 2

        # Separate session verifies allocate_daily_deep_analysis(commit=True) persisted changes
        async with factory() as verify_session:
            for jid in (analyzed_job.id, rejected_job.id):
                job_row = await verify_session.get(Job, jid)
                assert job_row is not None
                assert job_row.lifecycle_status == JobLifecycleStatus.DEEP_ANALYSIS_PENDING

                pq_row = (
                    await verify_session.execute(
                        select(PriorityQueueItem).where(PriorityQueueItem.job_id == jid)
                    )
                ).scalar_one_or_none()
                assert pq_row is not None
                assert pq_row.status == "DEEP_ANALYSIS_PENDING"

    async def test_deep_analysis_tick_persists_item_1_even_when_item_2_fails_or_crashes(
        self,
        db_session: AsyncSession,
        test_settings: Settings,
        monkeypatch: pytest.MonkeyPatch,
        _stub_public_dns: None,
    ) -> None:
        source = _make_source(name="BUG03 Deep Source", base_url="https://bug03d.example.org/jobs")
        db_session.add(source)
        await db_session.flush()

        job1 = _make_job(source.id, idx=1, lifecycle_status=JobLifecycleStatus.QUALIFIED)
        job2 = _make_job(source.id, idx=2, lifecycle_status=JobLifecycleStatus.QUALIFIED)
        db_session.add_all([job1, job2])
        await db_session.flush()

        ev1 = JobEvidence(
            job_id=job1.id,
            evidence_type="raw_capture",
            field_name="description",
            quoted_text="FastAPI contract 1",
            source_url=job1.canonical_url,
        )
        ev2 = JobEvidence(
            job_id=job2.id,
            evidence_type="raw_capture",
            field_name="description",
            quoted_text="FastAPI contract 2",
            source_url=job2.canonical_url,
        )
        pq1 = PriorityQueueItem(
            job_id=job1.id,
            priority_rank=1,
            score_snapshot=Decimal("92.00"),
            evidence_confidence=Decimal("0.920"),
            freshness_at=datetime.now(timezone.utc),
            status="DEEP_ANALYSIS_PENDING",
            scheduled_at=datetime.now(timezone.utc),
        )
        pq2 = PriorityQueueItem(
            job_id=job2.id,
            priority_rank=2,
            score_snapshot=Decimal("82.00"),
            evidence_confidence=Decimal("0.900"),
            freshness_at=datetime.now(timezone.utc),
            status="DEEP_ANALYSIS_PENDING",
            scheduled_at=datetime.now(timezone.utc),
        )
        db_session.add_all([ev1, ev2, pq1, pq2])
        await db_session.commit()

        call_count = 0

        def _deep_handler(_request: GeminiRequest) -> dict[str, Any]:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return {
                    "schema_version": "deep-analysis-output.v1",
                    "deliverables_summary": "Async FastAPI backend service.",
                    "implementation_scope": "API routes, schema validation, and tests.",
                    "skill_gaps": [],
                    "delivery_risks": ["Scope boundary clarification"],
                    "clarification_questions": ["What auth mechanism is required?"],
                    "recommended_action": "pursue",
                    "proposal_outline": "1. Define API contract.\n2. Implement FastAPI endpoints.",
                    "confidence": 0.92,
                    "evidence_ids": [str(ev1.id)],
                }
            raise RuntimeError("Simulated deep-analysis failure on item 2")

        mock_client = MockGeminiClient(handler=_deep_handler)
        monkeypatch.setattr(worker_main, "GoogleGenAIClient", lambda settings=None: mock_client)

        # Also prove item #1 is already committed even if item #2 triggers an unhandled crash
        real_mark_completed = PriorityQueueService.mark_completed

        async def _crash_on_job2_mark(
            session: AsyncSession,
            job_id: uuid.UUID,
            *,
            status: str = "COMPLETED",
        ) -> PriorityQueueItem | None:
            if job_id == job2.id:
                raise RuntimeError("Unhandled crash during item 2 mark_completed")
            return await real_mark_completed(session, job_id, status=status)

        monkeypatch.setattr(
            worker_main.PriorityQueueService,
            "mark_completed",
            _crash_on_job2_mark,
        )

        worker_settings = test_settings.model_copy(
            update={"gemini_api_key": "test-gemini-bug03-key-0001"}
        )

        with pytest.raises(RuntimeError, match="Unhandled crash during item 2 mark_completed"):
            await run_deep_analysis_tick({"settings": worker_settings})

        factory = get_session_factory()
        async with factory() as verify_session:
            deep_1 = (
                await verify_session.execute(
                    select(JobAnalysis).where(
                        JobAnalysis.job_id == job1.id,
                        JobAnalysis.analysis_kind == AnalysisKind.DEEP_ANALYSIS,
                    )
                )
            ).scalar_one_or_none()
            assert deep_1 is not None

            pq1_row = (
                await verify_session.execute(
                    select(PriorityQueueItem).where(PriorityQueueItem.job_id == job1.id)
                )
            ).scalar_one()
            assert pq1_row.status == "COMPLETED"

            # Item #2 remained rolled back at DEEP_ANALYSIS_PENDING
            pq2_row = (
                await verify_session.execute(
                    select(PriorityQueueItem).where(PriorityQueueItem.job_id == job2.id)
                )
            ).scalar_one()
            assert pq2_row.status == "DEEP_ANALYSIS_PENDING"


# ---------------------------------------------------------------------------
# 3. BUG-05: WorkerSettings.cron_jobs deep analysis daily schedule
# ---------------------------------------------------------------------------


class TestBug05WorkerCronSchedule:
    """Verify run_deep_analysis_tick runs daily at 03:15 UTC."""

    def test_deep_analysis_cron_is_daily_0315(self) -> None:
        matches = [
            cron_job
            for cron_job in WorkerSettings.cron_jobs
            if getattr(cron_job, "coroutine", None) is run_deep_analysis_tick
        ]
        assert len(matches) == 1
        deep_cron = matches[0]
        assert deep_cron.hour == 3
        assert deep_cron.minute == 15


# ---------------------------------------------------------------------------
# 4. BUG-06: DiscoveryRunner permanent 403 classification & auto-disable after 5
# ---------------------------------------------------------------------------


class _PartialThen403Adapter(SourceAdapter):
    """Test adapter returning 1 valid item on page 1, then raising HTTP 403 on page 2."""

    def __init__(self, *, source_id: uuid.UUID, base_url: str) -> None:
        super().__init__(source_id=source_id, base_url=base_url)

    async def validate_config(self) -> None:
        return None

    async def health_check(self) -> SourceHealthCheckResult:
        return SourceHealthCheckResult(healthy=True, status="healthy", detail="ok")

    def normalize(self, raw_item: dict[str, Any]) -> AdapterItemDTO:
        raise NotImplementedError

    async def fetch_page(
        self,
        cursor: str | None = None,
        since: datetime | None = None,
        limit: int = 25,
    ) -> FetchPageResult:
        if cursor is None:
            return FetchPageResult(
                items=[
                    AdapterItemDTO(
                        source_key=f"item-{uuid.uuid4().hex[:8]}",
                        source_url="https://bug06.example.org/jobs/1",
                        retrieved_at=datetime.now(timezone.utc),
                        title="Remote Python FastAPI Contract",
                        description="Freelance remote FastAPI API project.",
                        location_text="United States",
                        published_at=datetime.now(timezone.utc),
                        metadata={"country_code": "US"},
                    )
                ],
                next_cursor="page-2",
                has_more=True,
                errors=[],
            )
        req = httpx.Request("GET", "https://bug06.example.org/jobs?page=2")
        resp = httpx.Response(403, request=req)
        raise httpx.HTTPStatusError("403 Forbidden", request=req, response=resp)

    async def get_rate_limit_state(self) -> RateLimitState:
        return RateLimitState(requests_per_minute=60, remaining=59)

    async def close(self) -> None:
        return None


class TestBug06DiscoveryPermanentFailureAndAutoDisable:
    """Verify permanent 403 error fails run, auto-disables at 5, and clean run resets."""

    async def test_permanent_403_after_partial_record_auto_disables_at_5_failures(
        self,
        db_session: AsyncSession,
        test_settings: Settings,
        _stub_public_dns: None,
    ) -> None:
        source = _make_source(
            name="BUG06 Failing Source",
            base_url="https://bug06.example.org/jobs",
            consecutive_failures=0,
        )
        db_session.add(source)
        await db_session.commit()

        runner = DiscoveryRunner(
            settings=test_settings,
            redis_wrapper=_FailingRedisWrapper(),
        )
        adapter = _PartialThen403Adapter(source_id=source.id, base_url=source.base_url)

        for expected_failures in range(1, 6):
            summary = await runner.run_source(
                db_session,
                source,
                adapter,
                discovery_paused=False,
                actor_id="test_bug06",
                close_adapter=False,
            )
            await db_session.commit()

            assert summary.records_seen == 1
            assert summary.status == "FAILED"
            assert source.health_status == SourceHealthStatus.FAILED
            assert source.consecutive_failures == expected_failures
            if expected_failures < 5:
                assert source.enabled is True
            else:
                assert source.enabled is False

        audit_row = (
            await db_session.execute(
                select(AuditEvent).where(
                    AuditEvent.entity_id == str(source.id),
                    AuditEvent.action == "SOURCE_AUTO_DISABLED",
                )
            )
        ).scalar_one_or_none()
        assert audit_row is not None
        assert audit_row.after_json == {"enabled": False, "consecutive_failures": 5}

    async def test_clean_run_resets_consecutive_failures_to_zero(
        self,
        db_session: AsyncSession,
        test_settings: Settings,
        _stub_public_dns: None,
    ) -> None:
        source = _make_source(
            name="BUG06 Recovering Source",
            base_url="https://bug06-recover.example.org/jobs",
            health_status=SourceHealthStatus.FAILED,
            consecutive_failures=4,
        )
        db_session.add(source)
        await db_session.commit()

        adapter = MockFixtureAdapter(
            source_id=source.id,
            base_url=source.base_url,
            items=[
                {
                    "id": "recover-1",
                    "url": "https://bug06-recover.example.org/jobs/recover-1",
                    "title": "Remote FastAPI Contract",
                    "description": "Remote freelance contract.",
                    "location": "United States",
                    "metadata": {"country_code": "US"},
                }
            ],
        )
        runner = DiscoveryRunner(
            settings=test_settings,
            redis_wrapper=_FailingRedisWrapper(),
        )
        summary = await runner.run_source(
            db_session,
            source,
            adapter,
            discovery_paused=False,
            actor_id="test_bug06_recover",
        )
        await db_session.commit()

        assert summary.status == "SUCCESS"
        assert source.health_status == SourceHealthStatus.HEALTHY
        assert source.consecutive_failures == 0


# ---------------------------------------------------------------------------
# 5. BUG-07: Gemini SDK/Pool client caching & cleanup
# ---------------------------------------------------------------------------


class TestBug07GeminiSdkClientCachingAndCleanup:
    """Verify GoogleGenAIClient SDK cache reuse, QuotaRotatingGeminiClient reuse, and cleanup."""

    async def test_sdk_client_caching_pool_reuse_and_aclose(
        self,
        test_settings: Settings,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await aclose_cached_sdk_clients()

        created_clients: list[Any] = []

        class _StubModels:
            async def generate_content(self, **kwargs: Any) -> Any:
                return type(
                    "_StubRawResp",
                    (),
                    {
                        "text": '{"ok": true}',
                        "parsed": {"ok": True},
                        "usage_metadata": None,
                        "response_id": "stub-resp-1",
                    },
                )()

        class _StubAio:
            def __init__(self) -> None:
                self.models = _StubModels()
                self.close_calls = 0

            async def aclose(self) -> None:
                self.close_calls += 1

        class _StubSdkClient:
            def __init__(self, *, api_key: str, http_options: Any) -> None:
                self.api_key = api_key
                self.http_options = http_options
                self.aio = _StubAio()
                created_clients.append(self)

        monkeypatch.setattr(gemini_client_mod.genai, "Client", _StubSdkClient)

        c1 = GoogleGenAIClient(settings=test_settings, api_key="key-alpha", timeout_seconds=30.0)
        c2 = GoogleGenAIClient(settings=test_settings, api_key="key-alpha", timeout_seconds=30.0)
        c3 = GoogleGenAIClient(settings=test_settings, api_key="key-alpha", timeout_seconds=45.0)

        req = GeminiRequest(system_instruction="sys", user_content="usr")
        await c1.generate_structured(req)
        await c2.generate_structured(req)
        assert len(created_clients) == 1

        await c3.generate_structured(req)
        assert len(created_clients) == 2

        pool_client = QuotaRotatingGeminiClient(
            settings=test_settings,
            api_keys=["key-alpha"],
            model="gemini-2.5-flash",
        )
        inner_1 = pool_client._build_inner_client(api_key="key-alpha", model="gemini-2.5-flash")
        inner_2 = pool_client._build_inner_client(api_key="key-alpha", model="gemini-2.5-flash")
        assert inner_1 is inner_2

        # Default timeout_seconds=60.0 creates a separate cache entry for (key-alpha, 60000)
        await pool_client.generate_structured(req)
        assert len(created_clients) == 3

        assert len(gemini_client_mod._SDK_CLIENT_CACHE) == 3
        await aclose_cached_sdk_clients()
        assert len(gemini_client_mod._SDK_CLIENT_CACHE) == 0
        assert all(stub.aio.close_calls == 1 for stub in created_clients)


# ---------------------------------------------------------------------------
# 6. BUG-08: _client_rate_limit_key & trust_cloudflare_headers
# ---------------------------------------------------------------------------


class TestBug08CloudflareRateLimitKey:
    """Verify CF-Connecting-IP trust gating and malformed-IP fallback."""

    @staticmethod
    def _build_request(
        *,
        client_host: str = "10.0.0.5",
        cf_ip: str | None = None,
    ) -> Request:
        headers: list[tuple[bytes, bytes]] = []
        if cf_ip is not None:
            headers.append((b"cf-connecting-ip", cf_ip.encode("latin-1")))
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/auth/login",
            "headers": headers,
            "client": (client_host, 54321),
        }
        return Request(scope)

    def test_cf_header_ignored_when_untrusted(self, test_settings: Settings) -> None:
        cfg = test_settings.model_copy(update={"trust_cloudflare_headers": False})
        req = self._build_request(client_host="10.0.0.5", cf_ip="203.0.113.42")
        assert auth_routes._client_rate_limit_key(req, settings=cfg) == "10.0.0.5"

    def test_cf_header_honored_when_trusted_and_valid(self, test_settings: Settings) -> None:
        cfg = test_settings.model_copy(update={"trust_cloudflare_headers": True})
        req_v4 = self._build_request(client_host="10.0.0.5", cf_ip="203.0.113.42")
        assert auth_routes._client_rate_limit_key(req_v4, settings=cfg) == "203.0.113.42"

        req_v6 = self._build_request(client_host="10.0.0.5", cf_ip="2001:0db8::1")
        assert auth_routes._client_rate_limit_key(req_v6, settings=cfg) == "2001:db8::1"

    def test_cf_header_malformed_falls_back_to_client_host(self, test_settings: Settings) -> None:
        cfg = test_settings.model_copy(update={"trust_cloudflare_headers": True})
        req = self._build_request(client_host="10.0.0.5", cf_ip="spoofed-invalid, 1.2.3.4")
        assert auth_routes._client_rate_limit_key(req, settings=cfg) == "10.0.0.5"


# ---------------------------------------------------------------------------
# 7. BUG-09: run_discovery_tick per-source session isolation
# ---------------------------------------------------------------------------


class TestBug09DiscoveryTickSessionIsolation:
    """Verify one failing source does not roll back another source in run_discovery_tick."""

    async def test_run_discovery_tick_commits_source_a_when_source_b_crashes(
        self,
        db_session: AsyncSession,
        test_settings: Settings,
        monkeypatch: pytest.MonkeyPatch,
        _stub_public_dns: None,
    ) -> None:
        source_a = _make_source(
            name="BUG09 Source A",
            base_url="https://source-a.example.org/jobs",
            config_json={
                "adapter": "mock_fixture",
                "items": [
                    {
                        "id": "src-a-job-1",
                        "url": "https://source-a.example.org/jobs/1",
                        "title": "Remote FastAPI Contract",
                        "description": "Remote freelance FastAPI webhook project.",
                        "location": "United States",
                        "metadata": {"country_code": "US"},
                    }
                ],
            },
        )
        source_b = _make_source(
            name="BUG09 Source B",
            base_url="https://source-b.example.org/jobs",
            config_json={"adapter": "mock_fixture", "items": []},
        )
        db_session.add_all([source_a, source_b])
        await db_session.commit()

        real_build_adapter = build_adapter_for_source

        def _fail_for_source_b(src: Source) -> SourceAdapter:
            if src.id == source_b.id:
                raise RuntimeError("Simulated crash building Source B adapter")
            return real_build_adapter(src)

        monkeypatch.setattr(worker_main, "build_adapter_for_source", _fail_for_source_b)

        res = await run_discovery_tick(
            {"settings": test_settings, "redis_wrapper": _InMemoryRedisWrapper()}
        )
        assert res == {"status": "ok", "sources_scanned": 1, "errors": 1}

        factory = get_session_factory()
        async with factory() as verify_session:
            a_runs = list(
                (
                    await verify_session.execute(
                        select(SourceRun).where(SourceRun.source_id == source_a.id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(a_runs) == 1
            assert a_runs[0].status == "SUCCESS"

            a_raws = list(
                (
                    await verify_session.execute(
                        select(RawRecord).where(RawRecord.source_id == source_a.id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(a_raws) == 1

            a_jobs = list(
                (
                    await verify_session.execute(
                        select(Job).where(Job.primary_source_id == source_a.id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(a_jobs) == 1

            b_runs = list(
                (
                    await verify_session.execute(
                        select(SourceRun).where(SourceRun.source_id == source_b.id)
                    )
                )
                .scalars()
                .all()
            )
            assert len(b_runs) == 0


# ---------------------------------------------------------------------------
# 8. BUG-10: LoginRateLimiter Redis wrapper caching & reuse
# ---------------------------------------------------------------------------


class TestBug10LoginRateLimiterRedisReuse:
    """Verify LoginRateLimiter reuses a cached RedisClientWrapper without closing per call."""

    async def test_login_rate_limiter_reuses_cached_redis_wrapper(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        with security_mod._RATE_LIMIT_REDIS_LOCK:
            security_mod._RATE_LIMIT_REDIS_CACHE.clear()

        created_wrappers: list[Any] = []
        zsets: dict[str, dict[str, float]] = {}

        class _FakePipeline:
            def __init__(self) -> None:
                self._ops: list[tuple[str, tuple[Any, ...]]] = []

            def zremrangebyscore(self, key: str, min_score: Any, max_score: Any) -> _FakePipeline:
                self._ops.append(("zremrangebyscore", (key, min_score, max_score)))
                return self

            def zrange(
                self, key: str, start: int, stop: int, *, withscores: bool = False
            ) -> _FakePipeline:
                self._ops.append(("zrange", (key, start, stop, withscores)))
                return self

            def zadd(self, key: str, mapping: dict[str, float]) -> _FakePipeline:
                self._ops.append(("zadd", (key, mapping)))
                return self

            def expire(self, key: str, seconds: int) -> _FakePipeline:
                self._ops.append(("expire", (key, seconds)))
                return self

            async def execute(self) -> list[Any]:
                results: list[Any] = []
                for op, args in self._ops:
                    if op == "zremrangebyscore":
                        key, _min_s, max_s = args
                        bucket = zsets.setdefault(key, {})
                        removed = [m for m, score in bucket.items() if score <= float(max_s)]
                        for m in removed:
                            del bucket[m]
                        results.append(len(removed))
                    elif op == "zrange":
                        key, _start, _stop, withscores = args
                        items = sorted(zsets.get(key, {}).items(), key=lambda kv: kv[1])
                        results.append(items if withscores else [m for m, _ in items])
                    elif op == "zadd":
                        key, mapping = args
                        zsets.setdefault(key, {}).update(mapping)
                        results.append(len(mapping))
                    elif op == "expire":
                        results.append(True)
                return results

        class _FakeAsyncRedisClient:
            def pipeline(self, transaction: bool = True) -> _FakePipeline:
                return _FakePipeline()

        class _FakeRedisWrapper:
            def __init__(
                self,
                redis_url: str,
                *,
                connect_timeout: float = 2.0,
                socket_timeout: float = 2.0,
            ) -> None:
                self.redis_url = redis_url
                self.connect_timeout = connect_timeout
                self.socket_timeout = socket_timeout
                self.client = _FakeAsyncRedisClient()
                self.close_calls = 0
                created_wrappers.append(self)

            def get_client(self) -> _FakeAsyncRedisClient:
                return self.client

            async def delete(self, key: str) -> int:
                return 1 if zsets.pop(key, None) is not None else 0

            async def close(self) -> None:
                self.close_calls += 1

        monkeypatch.setattr(redis_client_mod, "RedisClientWrapper", _FakeRedisWrapper)

        try:
            limiter = LoginRateLimiter(max_attempts=2, window_seconds=300)
            redis_url = "redis://fake-rate-limit-test:6379/9"

            allowed1, retry1 = await limiter.check_allowed("203.0.113.99", redis_url=redis_url)
            assert (allowed1, retry1) == (True, 0)

            await limiter.record_failure("203.0.113.99", redis_url=redis_url)
            await limiter.record_failure("203.0.113.99", redis_url=redis_url)

            allowed2, retry2 = await limiter.check_allowed("203.0.113.99", redis_url=redis_url)
            assert allowed2 is False
            assert retry2 >= 1

            await limiter.reset("203.0.113.99", redis_url=redis_url)
            allowed3, retry3 = await limiter.check_allowed("203.0.113.99", redis_url=redis_url)
            assert (allowed3, retry3) == (True, 0)

            assert len(created_wrappers) == 1
            assert created_wrappers[0].close_calls == 0
        finally:
            with security_mod._RATE_LIMIT_REDIS_LOCK:
                security_mod._RATE_LIMIT_REDIS_CACHE.clear()


# ---------------------------------------------------------------------------
# 9. GAP-01: RemoteOKAdapter & RemotiveAdapter (MockTransport + SSRF)
# ---------------------------------------------------------------------------


class TestGap01RemoteOkAndRemotiveAdapters:
    """Verify RemoteOKAdapter and RemotiveAdapter registry, pagination, since filter, and SSRF."""

    async def test_remoteok_adapter_registry_pagination_since_and_ssrf(
        self,
        _stub_public_dns: None,
    ) -> None:
        source = _make_source(
            name="RemoteOK",
            base_url="https://remoteok.com/api",
            access_method=AccessMethod.OFFICIAL_API,
            config_json={"adapter": "remoteok"},
        )
        registered_adapter = build_adapter_for_source(source)
        assert isinstance(registered_adapter, RemoteOKAdapter)
        await registered_adapter.close()

        payload = [
            {"legal": "RemoteOK terms notice - metadata item 0"},
            {
                "id": "101",
                "position": "Legacy Backend Engineer",
                "company": "OldCorp",
                "url": "https://remoteok.com/remote-jobs/101",
                "description": "Older job listing",
                "location": "Worldwide",
                "date": "2026-12-01T10:00:00Z",
                "tags": ["python"],
                "salary_min": 50000,
                "salary_max": 70000,
            },
            {
                "id": "102",
                "position": "FastAPI Freelance Developer",
                "company": "Acme",
                "url": "/remote-jobs/102",
                "description": "Build FastAPI services",
                "location": "Remote US",
                "date": "2026-12-10T12:00:00Z",
                "tags": ["fastapi", "postgresql"],
                "salary_min": 80000,
                "salary_max": 110000,
            },
            {
                "id": "103",
                "position": "Async Python Architect",
                "company": "BetaLabs",
                "url": "https://remoteok.com/remote-jobs/103",
                "description": "Design distributed workers",
                "location": "Remote",
                "date": "2026-12-11T09:30:00Z",
                "tags": ["python", "arq"],
            },
        ]
        transport = httpx.MockTransport(
            lambda request: httpx.Response(200, json=payload, request=request)
        )
        async with httpx.AsyncClient(transport=transport) as mock_http:
            adapter = RemoteOKAdapter(
                source_id=source.id,
                base_url=source.base_url,
                http_client=mock_http,
            )
            await adapter.validate_config()

            page1 = await adapter.fetch_page(limit=2)
            assert [it.source_key for it in page1.items] == ["101", "102"]
            assert page1.has_more is True
            assert page1.next_cursor == "2"
            assert page1.items[1].source_url == "https://remoteok.com/remote-jobs/102"
            assert page1.items[1].metadata["company"] == "Acme"
            assert page1.items[1].metadata["annual_salary_min"] == 80000.0
            assert page1.items[1].metadata["salary_currency"] == "USD"
            assert "budget_min" not in page1.items[1].metadata

            page2 = await adapter.fetch_page(cursor=page1.next_cursor, limit=2)
            assert [it.source_key for it in page2.items] == ["103"]
            assert page2.has_more is False
            assert page2.next_cursor is None

            since_page = await adapter.fetch_page(
                since=datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc),
                limit=10,
            )
            assert [it.source_key for it in since_page.items] == ["102", "103"]

        for bad_url in ("http://remoteok.com/api", "https://127.0.0.1/api", "https://localhost/api"):
            bad_adapter = RemoteOKAdapter(base_url=bad_url)
            with pytest.raises(SSRFBlockedError):
                await bad_adapter.validate_config()
            await bad_adapter.close()

    async def test_remotive_adapter_registry_pagination_since_and_ssrf(
        self,
        _stub_public_dns: None,
    ) -> None:
        source = _make_source(
            name="Remotive",
            base_url="https://remotive.com/api/remote-jobs",
            access_method=AccessMethod.OFFICIAL_API,
            config_json={"adapter": "remotive", "category": "software-dev"},
        )
        registered_adapter = build_adapter_for_source(source)
        assert isinstance(registered_adapter, RemotiveAdapter)
        await registered_adapter.close()

        captured_params: list[dict[str, str]] = []
        payload = {
            "jobs": [
                {
                    "id": 501,
                    "title": "Legacy Rails Developer",
                    "company_name": "LegacyCo",
                    "url": "https://remotive.com/remote-jobs/501",
                    "description": "Maintain Rails app",
                    "candidate_required_location": "USA Only",
                    "publication_date": "2026-12-01T08:00:00Z",
                    "category": "Software Development",
                    "job_type": "contract",
                    "salary": "$90k - $110k",
                    "tags": ["ruby"],
                },
                {
                    "id": 502,
                    "title": "FastAPI Platform Engineer",
                    "company_name": "CloudNine",
                    "url": "https://remotive.com/remote-jobs/502",
                    "description": "FastAPI microservices",
                    "candidate_required_location": "Worldwide",
                    "publication_date": "2026-12-10T14:00:00Z",
                    "category": "Software Development",
                    "job_type": "freelance",
                    "salary": "$70/hr",
                    "tags": ["python", "fastapi"],
                },
                {
                    "id": 503,
                    "title": "Next.js & FastAPI Fullstack",
                    "company_name": "DeltaOps",
                    "url": "https://remotive.com/remote-jobs/503",
                    "description": "Build operator portal",
                    "candidate_required_location": "Americas",
                    "publication_date": "2026-12-12T09:00:00Z",
                    "category": "Software Development",
                    "job_type": "contract",
                    "tags": ["nextjs", "fastapi"],
                },
            ]
        }

        def _remotive_handler(request: httpx.Request) -> httpx.Response:
            captured_params.append(dict(request.url.params))
            return httpx.Response(200, json=payload, request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(_remotive_handler)) as mock_http:
            adapter = RemotiveAdapter(
                source_id=source.id,
                base_url=source.base_url,
                config={"category": "software-dev"},
                http_client=mock_http,
            )
            await adapter.validate_config()

            page1 = await adapter.fetch_page(limit=1)
            assert [it.source_key for it in page1.items] == ["501"]
            assert page1.has_more is True
            assert page1.next_cursor == "1"
            assert captured_params[0] == {"category": "software-dev"}

            page2 = await adapter.fetch_page(cursor=page1.next_cursor, limit=2)
            assert [it.source_key for it in page2.items] == ["502", "503"]
            assert page2.has_more is False
            assert page2.next_cursor is None
            assert page2.items[0].location_text == "Worldwide"
            assert page2.items[0].metadata["company"] == "CloudNine"
            assert page2.items[0].metadata["salary_label"] == "$70/hr"

            since_page = await adapter.fetch_page(
                since=datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc),
                limit=10,
            )
            assert [it.source_key for it in since_page.items] == ["502", "503"]

        for bad_url in (
            "http://remotive.com/api/remote-jobs",
            "https://10.0.0.1/api/remote-jobs",
            "https://metadata.google.internal/computeMetadata/v1/",
        ):
            bad_adapter = RemotiveAdapter(base_url=bad_url)
            with pytest.raises(SSRFBlockedError):
                await bad_adapter.validate_config()
            await bad_adapter.close()


# ---------------------------------------------------------------------------
# 10. GAP-03: worker_enable_* toggles
# ---------------------------------------------------------------------------


class TestGap03WorkerEnableToggles:
    """Verify worker_enable_* flags short-circuit ticks without mutating DB state."""

    async def test_worker_enable_flags_false_return_disabled_without_db_mutation(
        self,
        db_session: AsyncSession,
        test_settings: Settings,
    ) -> None:
        source = _make_source(
            name="GAP03 Source",
            base_url="https://gap03.example.org/jobs",
            config_json={
                "adapter": "mock_fixture",
                "items": [
                    {
                        "id": "gap03-item",
                        "url": "https://gap03.example.org/jobs/1",
                        "title": "Remote FastAPI Contract",
                        "description": "Remote freelance contract.",
                        "location": "United States",
                        "metadata": {"country_code": "US"},
                    }
                ],
            },
        )
        db_session.add(source)
        await db_session.flush()

        prefiltered_job = _make_job(
            source.id, idx=1, lifecycle_status=JobLifecycleStatus.PREFILTERED
        )
        deep_job = _make_job(source.id, idx=2, lifecycle_status=JobLifecycleStatus.QUALIFIED)
        db_session.add_all([prefiltered_job, deep_job])
        await db_session.flush()

        pq_item = PriorityQueueItem(
            job_id=deep_job.id,
            priority_rank=1,
            score_snapshot=Decimal("90.00"),
            evidence_confidence=Decimal("0.900"),
            freshness_at=datetime.now(timezone.utc),
            status="DEEP_ANALYSIS_PENDING",
            scheduled_at=datetime.now(timezone.utc),
        )
        db_session.add(pq_item)
        await db_session.commit()

        disabled_cfg = test_settings.model_copy(
            update={
                "gemini_api_key": "test-gemini-gap03-key-0001",
                "worker_enable_discovery": False,
                "worker_enable_ai_batch": False,
                "worker_enable_deep_analysis": False,
            }
        )

        disc_res = await run_discovery_tick({"settings": disabled_cfg})
        ai_res = await run_ai_batch_tick({"settings": disabled_cfg})
        deep_res = await run_deep_analysis_tick({"settings": disabled_cfg})

        assert disc_res == {"status": "disabled", "sources_scanned": 0}
        assert ai_res == {"status": "disabled", "processed": 0}
        assert deep_res == {"status": "disabled", "analyzed": 0}

        factory = get_session_factory()
        async with factory() as verify_session:
            run_count = (
                await verify_session.execute(select(func.count()).select_from(SourceRun))
            ).scalar_one()
            assert run_count == 0

            pre_row = await verify_session.get(Job, prefiltered_job.id)
            assert pre_row is not None
            assert pre_row.lifecycle_status == JobLifecycleStatus.PREFILTERED

            pq_row = await verify_session.get(PriorityQueueItem, pq_item.id)
            assert pq_row is not None
            assert pq_row.status == "DEEP_ANALYSIS_PENDING"


# ---------------------------------------------------------------------------
# 11. GAP-04: GET /api/v1/health/metrics
# ---------------------------------------------------------------------------


class TestGap04HealthMetricsEndpoint:
    """Verify GET /api/v1/health/metrics auth enforcement and operational payload."""

    async def test_health_metrics_auth_and_payload(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
        db_session: AsyncSession,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        unauth_resp = await client.get("/api/v1/health/metrics")
        assert unauth_resp.status_code == 401

        healthy_src = _make_source(
            name="GAP04 Healthy",
            base_url="https://gap04-healthy.example.org/jobs",
            enabled=True,
            health_status=SourceHealthStatus.HEALTHY,
            consecutive_failures=0,
        )
        failed_src = _make_source(
            name="GAP04 Failed",
            base_url="https://gap04-failed.example.org/jobs",
            enabled=True,
            health_status=SourceHealthStatus.FAILED,
            consecutive_failures=2,
        )
        auto_disabled_src = _make_source(
            name="GAP04 AutoDisabled",
            base_url="https://gap04-disabled.example.org/jobs",
            enabled=False,
            health_status=SourceHealthStatus.FAILED,
            consecutive_failures=5,
        )
        db_session.add_all([healthy_src, failed_src, auto_disabled_src])
        await db_session.flush()

        j1 = _make_job(healthy_src.id, idx=1, lifecycle_status=JobLifecycleStatus.PREFILTERED)
        j2 = _make_job(healthy_src.id, idx=2, lifecycle_status=JobLifecycleStatus.PREFILTERED)
        j3 = _make_job(healthy_src.id, idx=3, lifecycle_status=JobLifecycleStatus.QUALIFIED)
        db_session.add_all([j1, j2, j3])

        dlq_p1 = DlqItem(
            queue_name="ai_analysis",
            task_name="ai_initial_batch_analysis",
            entity_type="job",
            entity_id=str(j1.id),
            idempotency_key=f"gap04-p1-{uuid.uuid4()}",
            payload_json={"job_id": str(j1.id)},
            error_code="AI_ERROR",
            error_message="Err 1",
            status="PENDING",
        )
        dlq_p2 = DlqItem(
            queue_name="ai_analysis",
            task_name="deep_analysis",
            entity_type="job",
            entity_id=str(j2.id),
            idempotency_key=f"gap04-p2-{uuid.uuid4()}",
            payload_json={"job_id": str(j2.id)},
            error_code="AI_ERROR",
            error_message="Err 2",
            status="PENDING",
        )
        dlq_resolved = DlqItem(
            queue_name="ai_analysis",
            task_name="deep_analysis",
            entity_type="job",
            entity_id=str(j3.id),
            idempotency_key=f"gap04-res-{uuid.uuid4()}",
            payload_json={"job_id": str(j3.id)},
            error_code="AI_ERROR",
            error_message="Err 3",
            status="RESOLVED",
        )
        db_session.add_all([dlq_p1, dlq_p2, dlq_resolved])
        await db_session.commit()

        hb_iso = (datetime.now(timezone.utc) - timedelta(seconds=12)).isoformat()

        class _StubHeartbeatRedis:
            def __init__(
                self,
                redis_url: str,
                *,
                connect_timeout: float = 0.5,
                socket_timeout: float = 0.5,
            ) -> None:
                self.redis_url = redis_url

            async def get(self, key: str) -> str | None:
                return hb_iso

            async def close(self) -> None:
                return None

        monkeypatch.setattr(health_routes, "RedisClientWrapper", _StubHeartbeatRedis)

        resp = await client.get("/api/v1/health/metrics", headers=auth_headers)
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["dlq_pending_count"] == 2
        assert data["jobs_by_lifecycle"] == {"PREFILTERED": 2, "QUALIFIED": 1}
        assert data["failed_sources_count"] == 2
        assert data["auto_disabled_sources_count"] == 1
        assert isinstance(data["worker_heartbeat_age_seconds"], float)
        assert 10.0 <= data["worker_heartbeat_age_seconds"] <= 30.0


# ---------------------------------------------------------------------------
# 12. NEW-02: run_discovery_tick ConflictError lock vs non-lock error counting
# ---------------------------------------------------------------------------


class TestNew02DiscoveryConflictErrorHandling:
    """Verify lock ConflictError is skipped without error while non-lock ConflictError increments errors."""

    async def test_run_discovery_tick_distinguishes_lock_and_non_lock_conflicts(
        self,
        db_session: AsyncSession,
        test_settings: Settings,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        source_lock = _make_source(
            name="NEW02 Lock Conflict Source",
            base_url="https://new02-lock.example.org/jobs",
            config_json={"adapter": "mock_fixture", "items": []},
        )
        source_other = _make_source(
            name="NEW02 Lifecycle Conflict Source",
            base_url="https://new02-other.example.org/jobs",
            config_json={"adapter": "mock_fixture", "items": []},
        )
        db_session.add_all([source_lock, source_other])
        await db_session.commit()

        called_source_ids: list[uuid.UUID] = []

        async def _fake_run_source(
            self: DiscoveryRunner,
            session: AsyncSession,
            source: Source,
            adapter: SourceAdapter,
            **kwargs: Any,
        ) -> Any:
            called_source_ids.append(source.id)
            if source.id == source_lock.id:
                raise ConflictError(
                    "Discovery scan already in progress",
                    details={"lock_key": f"source_scan:{source_lock.id}"},
                )
            raise ConflictError(
                "Unexpected lifecycle conflict",
                details={"status": "conflict"},
            )

        monkeypatch.setattr(DiscoveryRunner, "run_source", _fake_run_source)

        result = await run_discovery_tick(
            {"settings": test_settings, "redis_wrapper": _InMemoryRedisWrapper()}
        )

        assert set(called_source_ids) == {source_lock.id, source_other.id}
        assert result == {"status": "ok", "sources_scanned": 0, "errors": 1}


# ---------------------------------------------------------------------------
# 13. SPEC-01: AdaptiveScheduleCalculator integration in DiscoveryRunner
# ---------------------------------------------------------------------------


class _Transient503Adapter(SourceAdapter):
    """Test adapter raising a transient HTTP 503 error during fetch_page."""

    def __init__(self, *, source_id: uuid.UUID, base_url: str) -> None:
        super().__init__(source_id=source_id, base_url=base_url)

    async def validate_config(self) -> None:
        return None

    async def health_check(self) -> SourceHealthCheckResult:
        return SourceHealthCheckResult(healthy=False, status="degraded", detail="503")

    def normalize(self, raw_item: dict[str, Any]) -> AdapterItemDTO:
        raise NotImplementedError

    async def fetch_page(
        self,
        cursor: str | None = None,
        since: datetime | None = None,
        limit: int = 25,
    ) -> FetchPageResult:
        req = httpx.Request("GET", self.base_url)
        resp = httpx.Response(503, request=req)
        raise httpx.HTTPStatusError("503 Service Unavailable", request=req, response=resp)

    async def get_rate_limit_state(self) -> RateLimitState:
        return RateLimitState(requests_per_minute=60, remaining=59)

    async def close(self) -> None:
        return None


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


class TestSpec01AdaptiveScheduleAppliedInRunner:
    """Verify DiscoveryRunner applies adaptive scan interval backoff/speedup and audits changes."""

    async def test_high_error_rate_backs_off_scan_interval_and_writes_audit(
        self,
        db_session: AsyncSession,
        test_settings: Settings,
        _stub_public_dns: None,
    ) -> None:
        source = _make_source(
            name="SPEC01 Error Backoff Source",
            base_url="https://spec01-err.example.org/jobs",
        )
        assert source.scan_interval_seconds == 3600
        db_session.add(source)
        await db_session.commit()

        runner = DiscoveryRunner(
            settings=test_settings,
            redis_wrapper=_FailingRedisWrapper(),
        )
        adapter = _Transient503Adapter(source_id=source.id, base_url=source.base_url)

        summary = await runner.run_source(
            db_session,
            source,
            adapter,
            discovery_paused=False,
            actor_id="test_spec01_backoff",
        )
        await db_session.commit()

        assert summary.status == "FAILED"
        assert source.scan_interval_seconds == 5400

        run_row = await db_session.get(SourceRun, summary.source_run_id)
        assert run_row is not None
        assert run_row.finished_at is not None
        assert source.next_scan_at is not None

        delta_seconds = (
            _as_utc(source.next_scan_at) - _as_utc(run_row.finished_at)
        ).total_seconds()
        assert _as_utc(source.next_scan_at) >= _as_utc(run_row.finished_at) + timedelta(
            seconds=5400
        )
        assert abs(delta_seconds - 5400.0) <= 2.0

        audit_row = (
            await db_session.execute(
                select(AuditEvent).where(
                    AuditEvent.entity_id == str(source.id),
                    AuditEvent.action == "ADJUST_SOURCE_SCHEDULE",
                )
            )
        ).scalar_one_or_none()
        assert audit_row is not None
        assert audit_row.before_json == {"scan_interval_seconds": 3600}
        assert audit_row.after_json is not None
        assert audit_row.after_json["scan_interval_seconds"] == 5400

    async def test_high_qualified_yield_speeds_up_scan_interval_and_writes_audit(
        self,
        db_session: AsyncSession,
        test_settings: Settings,
        _stub_public_dns: None,
    ) -> None:
        source = _make_source(
            name="SPEC01 High Yield Source",
            base_url="https://spec01-yield.example.org/jobs",
        )
        assert source.scan_interval_seconds == 3600
        db_session.add(source)
        await db_session.flush()

        qualified_job = _make_job(
            source.id,
            idx=1,
            lifecycle_status=JobLifecycleStatus.QUALIFIED,
        )
        db_session.add(qualified_job)
        await db_session.commit()

        runner = DiscoveryRunner(
            settings=test_settings,
            redis_wrapper=_FailingRedisWrapper(),
        )
        adapter = MockFixtureAdapter(
            source_id=source.id,
            base_url=source.base_url,
            items=[],
        )

        summary = await runner.run_source(
            db_session,
            source,
            adapter,
            discovery_paused=False,
            actor_id="test_spec01_speedup",
        )
        await db_session.commit()

        assert summary.status == "SUCCESS"
        assert source.scan_interval_seconds == 2700

        run_row = await db_session.get(SourceRun, summary.source_run_id)
        assert run_row is not None
        assert run_row.finished_at is not None
        assert source.next_scan_at is not None

        delta_seconds = (
            _as_utc(source.next_scan_at) - _as_utc(run_row.finished_at)
        ).total_seconds()
        assert _as_utc(source.next_scan_at) >= _as_utc(run_row.finished_at) + timedelta(
            seconds=2700
        )
        assert abs(delta_seconds - 2700.0) <= 2.0

        audit_row = (
            await db_session.execute(
                select(AuditEvent).where(
                    AuditEvent.entity_id == str(source.id),
                    AuditEvent.action == "ADJUST_SOURCE_SCHEDULE",
                )
            )
        ).scalar_one_or_none()
        assert audit_row is not None
        assert audit_row.before_json == {"scan_interval_seconds": 3600}
        assert audit_row.after_json is not None
        assert audit_row.after_json["scan_interval_seconds"] == 2700
