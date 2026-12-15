# Tasks: IT Freelance Job Hunter

**Input:** [spec.md](./spec.md), [plan.md](./plan.md), [ADR-001-to-007.md](./adrs/ADR-001-to-007.md), [Constitution](../../.specify/memory/constitution.md)  
**Target Coverage:** 76 / 76 atomic functions (`1.1.1`–`7.2.9`)  
**Mandatory Separation:** Production code and test suites MUST be authored by separate specialists (`backend-engineer` / `database-architect` / `ai-agent-engineer` / `frontend-engineer` / `devops-engineer` vs `qa-test-engineer`), then audited read-only by `code-reviewer` and `security-auditor`.

---

## Phase 1: Setup & Foundation (Infrastructure, DB, Core API, Auth, Health)

- [x] T001 [P] `@devops-engineer` Create root project configs (`.gitignore`, `.dockerignore`, `.env.example`, `pyproject.toml`, `README.md`) per `plan.md` Baseline Lock
- [x] T002 [P] `@database-architect` Create SQLAlchemy 2.x async engine, UTC base mixins, and all 13 canonical models (`sources`, `source_runs`, `raw_records`, `jobs`, `job_evidence`, `job_analysis`, `job_scores`, `priority_queue_items`, `capabilities`, `contacts`, `outreach_messages`, `suppression_entries`, `audit_events`, `system_settings`, `job_notes`, `dlq_items`) with strict uppercase enums and check constraints in `backend/db/models/`
- [x] T003 `@database-architect` Create Alembic configuration (`backend/alembic.ini`, `backend/db/migrations/env.py`) and initial migration `0001_initial_schema.py` plus idempotent seed script `backend/db/seed.py` for `capabilities` (L1–L4) and `system_settings` (`OUTREACH_MODE=shadow`, `GMAIL_MCP_ALLOW_SEND=false`, `OUTREACH_GLOBAL_PAUSE=true`)
- [x] T004 [P] `@backend-engineer` Implement runtime configuration, fail-closed outreach env parsing, structured JSON logging with secret redaction + `correlation_id`, and standard error types in `backend/core/` (`config.py`, `logging.py`, `errors.py`, `security.py`)
- [x] T005 [P] `@backend-engineer` Implement Redis client, `arq` queue configuration, idempotency helper, and persistent DLQ repository in `backend/modules/queueing/`
- [x] T006 `@backend-engineer` [7.1.1] [7.2.8] [7.2.9] Implement FastAPI app, `{data, meta}` / `{error, meta}` response envelopes, operator JWT auth (`/api/v1/auth/*`), `/api/v1/health/live`, and `/api/v1/health/ready` in `backend/apps/api/`
- [x] T007 `@backend-engineer` [7.2.1] [7.2.2] [7.2.3] [7.2.4] [7.2.5] [7.2.6] [7.2.7] Implement settings/pause switches, capability matrix CRUD, audit events viewer, and DLQ endpoints in `backend/apps/api/routes/` (`settings.py`, `capabilities.py`, `audit.py`, `dlq.py`)
- [x] T008 `@qa-test-engineer` Write Phase 1 unit & integration tests (config fail-closed defaults, secret redaction, clean DB migration, auth 401/200, `/health/live` & `/health/ready`) in `backend/tests/unit/` and `backend/tests/integration/`

**Checkpoint (Gate A1):** Clean DB migrations apply, seed succeeds, health/auth/settings tests pass with zero leaked secrets.

---

## Phase 2: Source Registry, Scheduler & Discovery Framework (F01, F02)

- [x] T009 `@backend-engineer` [1.1.1] [1.1.2] [1.1.3] [1.1.4] [1.2.1] [1.2.2] [1.2.3] Implement Source Registry policy state machine (`PENDING_REVIEW`, `APPROVED`, `BLOCKED`, `REVIEW_DUE`), Upwork permanent block, and API routes in `backend/modules/sources/` and `backend/apps/api/routes/sources.py`
- [x] T010 `@backend-engineer` [2.1.3] [2.1.5] Implement `SourceAdapter` base contract, normalized `AdapterItemDTO`, SSRF URL/IP guard, and deterministic `MockFixtureAdapter` in `backend/integrations/source_adapters/`
- [x] T011 `@backend-engineer` [1.2.4] [1.2.5] [2.1.1] [2.1.2] [2.1.4] [2.2.2] [2.2.3] Implement due-source scheduler (`next_scan_at`), adaptive interval calculator, per-source Redis rate limiter, `APPROVED`-only execution gate, `source_runs` persistence, and partial error recording in `backend/modules/discovery/`
- [x] T012 `@qa-test-engineer` Write Phase 2 unit/contract/integration tests (unapproved/Upwork source blocked, SSRF private IP blocked, rate limit backoff, deterministic mock fixture pagination & partial failure) in `backend/tests/`

---

## Phase 3: Immutable Raw Capture, Normalization, Deduplication & Eligibility (F02, F03, F04)

- [x] T013 `@backend-engineer` [2.2.1] Implement immutable `raw_records` store with `content_hash` and retention expiry calculation before AI processing in `backend/modules/discovery/raw_store.py`
- [x] T014 `@backend-engineer` [3.1.1] [3.1.2] [3.1.3] [3.1.4] Implement text/date/currency/country/canonical-URL normalizer, deduplication fingerprint, evidence-preserving merge (never merging solely on title similarity), and merge audit log in `backend/modules/normalization/`
- [x] T015 `@backend-engineer` [3.2.1] [3.2.2] [3.2.3] [3.2.4] [3.2.5] Implement deterministic hard-filter rules (excluded countries US/CA/AU/EU/VN allow-scope vs India/Middle East/Japan excluded using explicit evidence only, full-time/onsite/relocation/travel reject, explicit `UNKNOWN`, evidence citation) and 12-state job lifecycle + audit transition helper in `backend/modules/eligibility/` and `backend/modules/audit/`
- [x] T016 `@qa-test-engineer` Write Phase 3 tests (idempotent fixture replay, title-collision non-merge, missing country/remote -> `UNKNOWN`, missing budget -> `budget_unknown`, full-time/onsite hard reject with evidence) in `backend/tests/`

---

## Phase 4: AI Analysis, Dynamic Batching, Scoring & Priority Queue (F05, F06, F07)

- [x] T017 `@ai-agent-engineer` [4.1.1] [4.1.2] [4.1.3] Implement Gemini provider adapter (`google-genai`), prompt-injection isolation wrapper, versioned input/output JSON schemas keyed strictly by `job_id`, and hybrid dynamic batcher (`<= 30` jobs/request, token-budget scaling) in `backend/integrations/gemini/` and `backend/modules/analysis/`
- [x] T018 `@ai-agent-engineer` [4.1.4] [4.1.5] [4.1.6] Implement partial-batch persistence (persist valid items, selectively retry only missing/invalid `job_id` items, reject unknown/duplicate IDs, route exhausted failures to `AI_FAILED` + DLQ) in `backend/modules/analysis/processor.py`
- [x] T019 `@backend-engineer` [4.2.1] [4.2.2] [4.2.3] [4.2.4] Implement deterministic 100-pt scoring engine (`PRIORITY` 80–100 / `REVIEW` 60–79 / `REJECT` < 60, `budget_unknown` neutral, hard filter override), manual disposition override with required reason, and reanalyze endpoint in `backend/modules/qualification/` and `backend/apps/api/routes/jobs.py`
- [x] T020 `@backend-engineer` [4.3.1] [4.3.2] Implement persistent `priority_queue_items` ranking (score, evidence confidence, freshness) and configurable Deep-Analysis daily quota allocator in `backend/modules/queueing/priority_queue.py` and `backend/apps/api/routes/priority_queue.py`
- [x] T021 `@qa-test-engineer` Write Phase 4 contract & integration tests (malformed JSON retry, partial batch persistence, unknown `job_id` rejection, prompt injection defense, deterministic scoring reproducibility, quota overflow queue) in `backend/tests/`

---

## Phase 5: Deep Analysis, Contact Discovery & Suppression (F08, F09)

- [x] T022 `@ai-agent-engineer` [4.3.3] [4.3.4] [4.3.5] Implement Deep Analysis schema/prompt generating scope summary, delivery risks, clarification questions, and non-committal proposal outline in `backend/modules/analysis/deep_analyzer.py`
- [x] T023 `@backend-engineer` [5.1.1] [5.1.2] [5.1.3] [5.1.4] [5.1.5] Implement evidence-backed email extractor, syntax & domain/MX validator, anti-guessing guard (reject any email without `job_evidence` span), and `GMAIL_READY` / `PLATFORM_ONLY` / `REJECTED` assignment in `backend/modules/contacts/`
- [x] T024 `@backend-engineer` [5.2.1] [5.2.2] [5.2.3] Implement `suppression_entries` service & `/api/v1/suppressions` routes with active normalized email/domain enforcement in `backend/modules/contacts/suppression.py` and `backend/apps/api/routes/suppressions.py`
- [x] T025 `@qa-test-engineer` Write Phase 5 tests (guessed email rejected, `PLATFORM_ONLY` never triggers Gmail draft/send, active suppression blocks contact) in `backend/tests/`

---

## Phase 6: Gmail Shadow / Approval Outreach & Reply Sync (F10)

- [x] T026 `@backend-engineer` [6.2.1] [6.2.2] [6.2.3] Implement Gmail OAuth2 headless VPS token loader (encrypted at rest), fail-closed `OutreachPolicyGate` (13-point gate; `SHADOW` always returns `403 SEND_BLOCKED`), and idempotent Gmail send adapter persisting `provider_message_id` & `provider_thread_id` in `backend/integrations/gmail/` and `backend/modules/outreach/policy_gate.py`
- [x] T027 `@ai-agent-engineer` [6.1.1] Implement EN/VI evidence-grounded outreach draft generator storing `evidence_ids` & template version without unapproved price/milestone claims in `backend/modules/outreach/drafter.py`
- [x] T028 `@backend-engineer` [6.1.3] [6.1.4] [6.1.5] [6.2.4] [6.2.5] Implement outreach draft CRUD (`PATCH` invalidates prior approval, `approve`, `reject`, `send` via Policy Gate), Gmail thread/reply synchronization, opt-out auto-suppression, and automatic follow-up cancellation on reply in `backend/modules/outreach/` and `backend/apps/api/routes/outreach.py`
- [x] T029 `@backend-engineer` [7.1.2] [7.1.3] [7.1.4] [7.1.5] [7.1.6] [7.1.7] [7.1.8] Complete dashboard summary/funnel (strict Draft vs Sent separation), source/worker health, server-filtered jobs list, job detail, archive, and job notes API endpoints in `backend/apps/api/routes/` (`dashboard.py`, `jobs.py`) and wire `arq` worker entrypoint in `backend/apps/worker/main.py`
- [x] T030 `@qa-test-engineer` Write Phase 6 tests (Shadow Mode always returns `403 SEND_BLOCKED`, edit invalidates approval, suppression blocks send, idempotency prevents duplicate send, reply cancels follow-ups) in `backend/tests/`

---

## Phase 7: Web Dashboard — Concept A "Signal Desk" (`apps/dashboard`)

- [x] T031 `@frontend-engineer` [7.1.1] Initialize Next.js 15 App Router + TypeScript + Tailwind CSS project, `:root` Concept A ("Signal Desk") CSS tokens (`#F8FAFC`/`#FFFFFF`/`#0F766E`, `Be Vietnam Pro` + `JetBrains Mono`), typed API client, persistent `Operate`-mode shell (top mode/pause banner + left sidebar), and Login screen (`S01`) in `apps/dashboard/`
- [x] T032 `@frontend-engineer` [7.1.2] [7.1.5] [7.1.6] Build Overview (`S02`: Draft vs Sent separated KPIs, worker/source health, action alerts) and Analytics (`S08`: funnel + source yield/cost table) in `apps/dashboard/src/app/page.tsx` and `apps/dashboard/src/app/analytics/page.tsx`
- [x] T033 `@frontend-engineer` [7.1.3] [7.1.4] [7.1.7] [7.1.8] [4.2.3] [4.2.4] Build server-paginated Jobs Explorer (`S03`) and Job Detail (`S04`: immutable evidence quotes, AI analysis, score breakdown, contact status, manual override, notes, reanalyze, archive — with strict XSS sanitization) in `apps/dashboard/src/app/jobs/`
- [x] T034 `@frontend-engineer` [4.3.1] [4.3.2] [1.1.1]–[1.2.5] [7.2.1]–[7.2.3] Build Priority Queue (`S05`), Sources Registry (`S07`: policy evidence & approval gating), and Capability Matrix editor (`S09`: L1–L4 versioned view) in `apps/dashboard/src/app/` (`priority-queue/`, `sources/`, `capabilities/`)
- [x] T035 `@frontend-engineer` [6.1.2]–[6.1.5] [5.2.1]–[5.2.3] [7.2.4]–[7.2.7] Build Outreach Console (`S06`: Drafts/Pending/Approved/Sent/Replies/Blocked/Suppression tabs, evidence preview, Shadow-safe controls), Settings & Ops (`S10`: mode, global pauses, DLQ), and Audit Log (`S11`) in `apps/dashboard/src/app/` (`outreach/`, `settings/`, `audit/`)
- [~] T036 `@qa-test-engineer` Write dashboard component/client unit & XSS tests (`node:test` + `renderToStaticMarkup` in `apps/dashboard/tests/dashboard.test.ts` — PARTIAL: downgraded runner; Vitest, Playwright E2E, and `@axe-core` a11y suites are not installed)

---

## Phase 8: VPS Docker Packaging (Solare 8GB/25GB) & Independent Audits

- [x] T037 `@devops-engineer` Create production/staging Dockerfiles (`backend/Dockerfile`, `apps/dashboard/Dockerfile`), `docker-compose.yml` (with log rotation, `cloudflared` tunnel profile, Caddy TLS alternative, resource limits), `infra/caddy/Caddyfile`, and `infra/scripts/backup_pg.sh` + `restore_pg.sh` + `retention_cleanup.sh`
- [x] T038 `@code-reviewer` Perform read-only architectural, SOLID, and spec/plan compliance review across backend, dashboard, and infra (using diff/file-based handoff)
- [x] T039 `@security-auditor` Perform read-only security audit (OWASP, SSRF, XSS, secret hygiene, prompt injection, fail-closed send gate verification)
- [x] T040 `@Main Agent` Run full test suites (`pytest`, `npm test` / `tsc --noEmit` / `next build`), execute `speckit-converge` check (76/76 atomic functions), and present Staging & Gate B/C readiness report.

---

## Phase 9: Controlled Auto Review *(Manual Gate D — Not Auto-Enabled)*
- [ ] T041 `@Main Agent` + `User` Review legal/jurisdiction rules, sender identity, Shadow/Approval pilot metrics, and explicit Gate D go/no-go approval.
