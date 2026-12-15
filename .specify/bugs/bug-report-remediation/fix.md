# Bug Fix: Full Audit Remediation (`Error/BUG_REPORT.md`)

- **Slug**: bug-report-remediation
- **Fixed**: 2026-12-13T20:07:00+07:00
- **Assessment**: ./assessment.md
- **Status**: applied

## Summary

Applied surgical fixes across worker orchestration, qualification queue enqueueing, discovery session/identity-map isolation, permanent vs transient source failure handling, Gemini SDK & Redis wrapper caching, Cloudflare IP rate-limit extraction, real RemoteOK/Remotive source adapters, authenticated `/api/v1/health/metrics`, production backup encryption guard, Docker Compose profile/env wiring, and GitHub Actions CI. `BUG-01` was confirmed invalid/already fixed at baseline (`pre-fix-baseline`).

## Changes

| File | Change | Notes |
|------|--------|-------|
| `backend/apps/worker/main.py` | modified | Daily deep-analysis cron (`hour=3, minute=15`), `job_timeout=900`, `ai_batch_max_jobs` cap, chunked commits (`BATCH_COMMIT_SIZE=5`), `commit=True` on `allocate_daily_deep_analysis`, per-item savepoint + commit in `run_deep_analysis_tick`, per-source session isolation, lock vs non-lock `ConflictError` distinction (`NEW-02`), `worker_enable_*` tick guards |
| `backend/modules/qualification/service.py` | modified | Auto-enqueue `PriorityQueueItem` inside `score_job` and `override_disposition` whenever `QUALIFIED` with `PRIORITY`/`REVIEW` |
| `backend/modules/normalization/deduplicator.py` | modified | Removed redundant `session.refresh()` calls after `flush()` |
| `backend/modules/discovery/raw_store.py` | modified | Removed redundant `session.refresh(record)` after `flush()` |
| `backend/modules/discovery/runner.py` | modified | Expunged `capture.record` & `ingest_res.job` per item; permanent vs transient error classification, `consecutive_failures` + auto-disable at `>= 5`; wired `AdaptiveScheduleCalculator.apply_to_source` before `next_scan_at` (`SPEC-01`) |
| `backend/db/models/source.py` | modified | Added `Source.consecutive_failures` column |
| `backend/db/migrations/versions/0002_source_consecutive_failures.py` | added | Alembic migration adding/dropping `sources.consecutive_failures` |
| `backend/modules/sources/schemas.py` | modified | Exposed `consecutive_failures` on `SourceData` |
| `backend/modules/sources/policy.py` | modified | Serialized `consecutive_failures`; reset counter to `0` on `approve_source(..., enable=True)` |
| `backend/modules/sources/service.py` | modified | Reset `consecutive_failures = 0` when `update_source(..., enabled=True)` |
| `backend/core/config.py` | modified | Added `trust_cloudflare_headers`, `ai_batch_max_jobs`, and `worker_enable_*` settings |
| `backend/core/security.py` | modified | Cached `RedisClientWrapper` in `LoginRateLimiter` + added `aclose_rate_limit_redis_clients()` |
| `backend/apps/api/routes/auth.py` | modified | Trusted `CF-Connecting-IP` validation gated on `settings.trust_cloudflare_headers` |
| `backend/apps/api/routes/health.py` | modified | Added authenticated `GET /api/v1/health/metrics` |
| `backend/apps/api/schemas.py` | modified | Added `HealthMetricsData` |
| `backend/apps/api/main.py` | modified | Closed cached Gemini SDK clients and rate-limit Redis wrappers in lifespan shutdown |
| `backend/modules/queueing/worker.py` | modified | Closed cached Gemini SDK clients in worker `shutdown()` |
| `backend/integrations/gemini/client.py` | modified | Cached `genai.Client` by `(api_key, timeout_ms)` + added `aclose_cached_sdk_clients()` |
| `backend/integrations/gemini/pool.py` | modified | Cached inner clients per `(api_key, model)` on `QuotaRotatingGeminiClient` + added `aclose()` |
| `backend/integrations/source_adapters/remoteok.py` | added | SSRF-safe `RemoteOKAdapter` with cursor pagination, `since` filter, and per-run feed cache |
| `backend/integrations/source_adapters/remotive.py` | added | SSRF-safe `RemotiveAdapter` with cursor pagination, `since` filter, and per-run feed cache |
| `backend/integrations/source_adapters/registry.py` | modified | Registered `"remoteok"` and `"remotive"` adapters |
| `infra/scripts/backup_pg.sh` | modified | Fail-loud (`exit 1`) in `APP_ENV=production` without `BACKUP_ENCRYPTION_KEY`; safe line-by-line `.env` parsing with UTF-8 BOM stripping and unparseable-line warning (`NEW-03`); off-VPS warning |
| `docker-compose.yml` | modified | Wired `TRUST_CLOUDFLARE_HEADERS`, `AI_BATCH_MAX_JOBS`, `WORKER_ENABLE_*`, and optional `--profile backup` service |
| `.env.example` | modified | Documented `BACKUP_ENCRYPTION_KEY`, `RCLONE_REMOTE`, `TRUST_CLOUDFLARE_HEADERS`, `AI_BATCH_MAX_JOBS`, and `WORKER_ENABLE_*` |
| `.github/workflows/ci.yml` | added | GitHub Actions CI: backend (`ruff check --select F,E9 backend`, advisory `mypy backend`, `pytest -q`) & dashboard (`typecheck`, `lint`, `dashboard.test.ts`) (`NEW-01`) |
| `apps/dashboard/eslint.config.mjs` | added | ESLint 9 `FlatCompat` config (`next/core-web-vitals`, `next/typescript`) (`NEW-01`) |
| `apps/dashboard/package.json` | modified | Changed `"lint"` from interactive `"next lint"` to `"eslint ."` (`NEW-01`) |
| `specs/001-it-freelance-job-hunter/spec.md` | modified | Reconciled Subsystem 7 count (`17 functions`), split `7.2.8` / `7.2.9`, removed draft notes (`SPEC-05`) |
| `specs/001-it-freelance-job-hunter/tasks.md` | modified | Checked `[x] T012, T016, T019, T020, T021`; marked `[~] T036` PARTIAL (`node:test` only) (`SPEC-02..04`) |
| `specs/001-it-freelance-job-hunter/traceability.md` | added | 76/76 atomic leaf traceability matrix (`SPEC-06`) |
| `backend/tests/integration/test_bug_remediation_regression.py` | added | 21 deterministic offline regression tests covering BUG-02..BUG-11, GAP-01, GAP-03, GAP-04, NEW-02, SPEC-01 |

## Tests Added or Updated

- `backend/tests/integration/test_bug_remediation_regression.py` — 21 tests covering `BUG-02`..`BUG-11`, `GAP-01`, `GAP-03`, `GAP-04`, `NEW-02`, and `SPEC-01`.

## Local Verification

- Commands run:
  - `python -m pytest -q` → `179 passed, 1 warning in 97.10s`
  - `python -m ruff check --select F,E9 backend` → `All checks passed!`
  - `apps/dashboard`: `npm run typecheck` (exit `0`), `npm run lint` (exit `0`), `dashboard.test.ts` (`12/12` passed)
  - `docker compose config --quiet` & `docker compose --profile backup config --quiet` → exit `0`
  - `bash -n infra/scripts/backup_pg.sh` + BOM / invalid-line / production guard execution → passed

## Deviations from Assessment

- `BUG-01` (`backend/modules/analysis/processor.py`) was marked invalid/already fixed prior to editing (`attempt = 0` was already outside `while pending_items:`).
- Added 4 reviewer-recommended hardening improvements (`session.begin_nested()` savepoint in `run_deep_analysis_tick`, removing redundant `enqueue_job` calls in worker ticks, resetting `consecutive_failures` on source re-enable/re-approve, and `aclose_rate_limit_redis_clients()` on API shutdown + feed caching in adapters).

## Follow-ups

- Populate `BACKUP_ENCRYPTION_KEY` (distinct from `TOKEN_ENCRYPTION_KEY`) and `RCLONE_REMOTE` in `.env` before deploying production backups.
- Run `alembic upgrade head` against existing PostgreSQL databases to apply `0002_source_consecutive_failures`.
- Optionally resolve the 326 pre-existing Ruff style warnings (`I001`, `E501`, `B008`) in a separate formatting pass.
