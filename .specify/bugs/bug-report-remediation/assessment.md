# Bug Assessment: Full Audit Remediation (`Error/BUG_REPORT.md`)

- **Slug**: bug-report-remediation
- **Created**: 2026-12-13T19:48:50+07:00
- **Source**: `Error/BUG_REPORT.md` (verified directly against source code and `pytest -q` baseline)
- **Verdict**: valid (11 verified code/config bugs + 1 partial bug + 5 gaps; BUG-01 is invalid/already fixed)
- **Severity**: critical

## Report (summarized & verified)

Verified against baseline commit `pre-fix-baseline` (`pytest -q`: 158 passed).
- **Invalid / Already Fixed**: `BUG-01` (`backend/modules/analysis/processor.py:391-422`) — `attempt = 0` is already outside `while pending_items:`, terminates at `attempt > max_retries`, and moves exhausted jobs to `AI_FAILED` + DLQ.
- **Verified Bugs**: `BUG-02`, `BUG-03`, `BUG-04`, `BUG-05`, `BUG-06` (partial: `FAILED` is set on 0 records, but lacks transient vs permanent error classification & consecutive-failure auto-disable), `BUG-07`, `BUG-08`, `BUG-09`, `BUG-10`, `BUG-11`, `BUG-12` (fixed: `git init` + `pre-fix-baseline` tag created), `BUG-13`.
- **Verified Gaps**: `GAP-01` (only `mock_fixture` adapter), `GAP-02` (backup script not wired to compose/cron), `GAP-03` (single worker without per-tick env toggles), `GAP-04` (no `/metrics` endpoint), `GAP-05` (no `.github/workflows/ci.yml`).
- **Already Present**: `docker-compose.yml` already configures `x-logging` (`json-file`, `max-size: "10m"`, `max-file: "3"`).

## Symptom

1. Worker batch/deep-analysis ticks can lose paid AI results on timeout (`BUG-02`, `BUG-11`), run deep analysis 24x/day instead of 1x/day (`BUG-05`), fail to commit quota allocations (`BUG-03a`), and drop manually overridden/rescued `QUALIFIED` jobs from the priority queue (`BUG-03b`).
2. Discovery runs use one giant session across 25 sources (`BUG-09`), retain ORM state via unnecessary `session.refresh()` calls (`BUG-04`), and fail to distinguish permanent vs transient source failures or auto-disable broken sources (`BUG-06`).
3. `QuotaRotatingGeminiClient` recreates `GoogleGenAIClient` / `genai.Client` on every retry without caching or `aclose()` cleanup (`BUG-07`).
4. Auth rate limiting ignores `CF-Connecting-IP` behind Cloudflare Tunnel (`BUG-08`) and recreates `RedisClientWrapper` on every call (`BUG-10`).
5. Production backups silently write unencrypted dumps when `BACKUP_ENCRYPTION_KEY` is missing (`BUG-13`), no real source adapters exist (`GAP-01`), worker ticks lack env toggles (`GAP-03`), no `/metrics` endpoint exists (`GAP-04`), and no CI workflow exists (`GAP-05`).

## Suspected Code Paths

- `backend/apps/worker/main.py` (`run_discovery_tick`, `run_ai_batch_tick`, `run_deep_analysis_tick`, `WorkerSettings`)
- `backend/modules/qualification/service.py` (`QualificationService.score_job`, `override_disposition`)
- `backend/modules/normalization/deduplicator.py` & `backend/modules/discovery/raw_store.py`
- `backend/modules/discovery/runner.py` & `backend/db/models/source.py`
- `backend/integrations/gemini/client.py`, `backend/integrations/gemini/pool.py`, `backend/modules/queueing/worker.py`, `backend/apps/api/main.py`
- `backend/core/config.py`, `backend/core/security.py`, `backend/apps/api/routes/auth.py`, `backend/apps/api/routes/health.py`
- `backend/integrations/source_adapters/registry.py`
- `infra/scripts/backup_pg.sh`, `docker-compose.yml`, `.env.example`, `.github/workflows/ci.yml`

## Root Cause Hypothesis

Orchestration-layer gaps (single-session batch loops, missing `commit=True` / chunk commits, missing enqueue hook inside `QualificationService`, uncached HTTP/SDK/Redis clients, missing trusted-proxy flag, missing production backup guard, and stubbed source adapters) introduced after core domain modules were built. Confidence: high.

## Proposed Remediation

**Preferred** (staged by non-overlapping file ownership):
1. **Stage 1A (`backend-engineer` — Worker, Discovery, Qualification, DB)**:
   - `backend/apps/worker/main.py`: `cron(run_deep_analysis_tick, hour=3, minute=15)`, `job_timeout = 900`, chunked commits (`BATCH_COMMIT_SIZE = 5`) in `run_ai_batch_tick` capped by `cfg.ai_batch_max_jobs`, per-item commit in `run_deep_analysis_tick` + `commit=True` on `allocate_daily_deep_analysis`, per-source isolated session + commit/rollback in `run_discovery_tick`, and `worker_enable_*` env guards on ticks.
   - `backend/modules/qualification/service.py`: enqueue into `PriorityQueueService.enqueue_job(...)` whenever `score_job` or `override_disposition` leaves a job `QUALIFIED` with `PRIORITY`/`REVIEW`.
   - `backend/modules/normalization/deduplicator.py` & `backend/modules/discovery/raw_store.py`: remove redundant `session.refresh(...)` calls after `flush()` and avoid identity-map bloat.
   - `backend/db/models/source.py` + Alembic migration `0002_source_consecutive_failures.py` + `backend/modules/discovery/runner.py`: add `consecutive_failures`, classify permanent vs transient errors, reset on `SUCCESS`, increment on `FAILED`, and auto-disable + audit after 5 consecutive failures.
2. **Stage 1B (`backend-engineer` — Config, Gemini Pool/Client, Security/Auth, Real Adapters, Metrics)**:
   - `backend/core/config.py`: add `trust_cloudflare_headers`, `ai_batch_max_jobs` (default `10`), and `worker_enable_*` flags.
   - `backend/integrations/gemini/client.py`, `pool.py`, `backend/modules/queueing/worker.py`, `backend/apps/api/main.py`: cache SDK `genai.Client` instances by `(api_key, timeout_ms)` and close all cached clients via `aclose_cached_sdk_clients()` on API/worker shutdown.
   - `backend/apps/api/routes/auth.py` & `backend/core/security.py`: validate `CF-Connecting-IP` when `settings.trust_cloudflare_headers` is `True`; reuse cached `RedisClientWrapper` in `LoginRateLimiter`.
   - `backend/integrations/source_adapters/remoteok.py`, `remotive.py`, `registry.py`: implement SSRF-safe `RemoteOKAdapter` and `RemotiveAdapter` and register both.
   - `backend/apps/api/routes/health.py`: add authenticated `GET /api/v1/health/metrics` returning `dlq_pending_count`, `jobs_by_lifecycle`, `failed_sources_count`, and `worker_heartbeat_age_seconds`.
3. **Stage 1C (`devops-engineer` — Infra, Backup, Compose, CI)**:
   - `infra/scripts/backup_pg.sh`: fail loud (`exit 1`) in `APP_ENV=production` when `BACKUP_ENCRYPTION_KEY` is unset (unless `ALLOW_UNENCRYPTED_BACKUP=true`).
   - `.env.example` & `docker-compose.yml`: expose `BACKUP_ENCRYPTION_KEY`, `RCLONE_REMOTE`, `TRUST_CLOUDFLARE_HEADERS`, `AI_BATCH_MAX_JOBS`, `WORKER_ENABLE_*`, and add optional `backup` profile service.
   - `.github/workflows/ci.yml`: run `ruff check backend` and `pytest -q`, plus Next.js `npm run typecheck && npm run lint`.
4. **Stage 2 (`qa-test-engineer`)**: add targeted unit & integration regression tests covering every fixed bug/gap, then run full `pytest -q`.
5. **Stage 3 (`code-reviewer`)**: read-only diff audit against `spec`/`assessment` and code quality rules.

**Files likely to change**:
- `backend/apps/worker/main.py`, `backend/modules/qualification/service.py`, `backend/modules/normalization/deduplicator.py`, `backend/modules/discovery/raw_store.py`, `backend/modules/discovery/runner.py`, `backend/db/models/source.py`, `backend/db/migrations/versions/0002_source_consecutive_failures.py`
- `backend/core/config.py`, `backend/core/security.py`, `backend/apps/api/routes/auth.py`, `backend/apps/api/routes/health.py`, `backend/apps/api/main.py`, `backend/modules/queueing/worker.py`, `backend/integrations/gemini/client.py`, `backend/integrations/gemini/pool.py`, `backend/integrations/source_adapters/remoteok.py`, `backend/integrations/source_adapters/remotive.py`, `backend/integrations/source_adapters/registry.py`
- `infra/scripts/backup_pg.sh`, `.env.example`, `docker-compose.yml`, `.github/workflows/ci.yml`
- `backend/tests/**` (owned strictly by `qa-test-engineer`)

## Risks & Considerations

- `QualificationService` auto-enqueuing must remain idempotent and compatible with existing `test_phase4_scoring_queue.py` and `test_phase6_outreach_api.py`.
- `GoogleGenAIClient` SDK caching must not break `monkeypatch.setattr(worker_main, "GoogleGenAIClient", ...)` or `client_factory` injection in `test_gemini_rotation.py`.
- `LoginRateLimiter` Redis caching must handle differing `redis_url` values across tests (`redis_url=""` vs `redis://localhost:6379/15`).
- Real adapters (`RemoteOKAdapter`, `RemotiveAdapter`) must only make outbound requests through `create_ssrf_safe_async_client` and must be tested offline with `respx` / `MockTransport` (no live network in `pytest`).

## Open Questions

- None blocking; `.env` production secrets (`BACKUP_ENCRYPTION_KEY`, `RCLONE_REMOTE`) must be populated by operator before production deployment.
