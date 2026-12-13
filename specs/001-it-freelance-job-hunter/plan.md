---
status: APPROVED # DRAFT | APPROVED
version: 1.0.0
selected_tech_stack: "Option A (Python 3.12+ / FastAPI + PostgreSQL 16 + Redis + ARQ + Next.js 15 + Docker Compose + Cloudflare Tunnel / Caddy)"
selected_ui_concept: "Concept A — Signal Desk (Crisp Daylight Ops)"
last_updated: "2026-12-13"
---

# Implementation Plan — IT Freelance Job Hunter

**Version:** 1.0.0 | **Date:** 2026-12-13 | **Status:** APPROVED — Ready for Implementation  
**Related:** [spec.md](./spec.md) | [Constitution](../../.specify/memory/constitution.md) | [Documents/01–14](../../Documents/)

---

## 0. Executive Summary & Tech Stack Options

| Field | Value |
|---|---|
| **Architecture Pattern** | Modular Monolith Backend + Dedicated Async Workers + Separate Web Dashboard |
| **Deployment Target** | Docker Compose on VPS (24/7 independent of user PC) |
| **Total Atomic Scope** | **76 atomic functions** across 7 Subsystems (`spec.md`) |
| **Phases** | Phase 0 (Decisions) → Phase 9 (Controlled Auto Review) |
| **Default Safety Posture** | `OUTREACH_MODE=shadow`, `GMAIL_MCP_ALLOW_SEND=false`, `OUTREACH_GLOBAL_PAUSE=true` |

### Tech Stack Options Comparison

| Criterion | Option A: FastAPI + ARQ + Next.js + Caddy (**Recommended**) | Option B: FastAPI + Celery + React/Vite + Nginx | Option C: NestJS + BullMQ + Next.js + Caddy |
|---|---|---|---|
| **Backend & Workers** | Python 3.12+ / FastAPI + `arq` (async Redis worker) | Python 3.12+ / FastAPI + Celery | TypeScript / NestJS + BullMQ |
| **Database & Migrations** | PostgreSQL 16 + SQLAlchemy 2 + Alembic | PostgreSQL 16 + SQLAlchemy 2 + Alembic | PostgreSQL 16 + Prisma / Drizzle |
| **Dashboard** | Next.js 15 (App Router, TypeScript, Tailwind) | React 19 + Vite SPA | Next.js 15 (App Router, TypeScript) |
| **Reverse Proxy** | Caddy 2 (auto TLS) | Nginx + Certbot | Caddy 2 |
| **Strengths** | Native async Python for Gemini/httpx/Gmail SDKs; lightweight Redis worker (`arq`); single-command Docker Compose; aligned with `Documents/03` | Battle-tested Celery retry/beat ecosystem | Single-language TypeScript across API, worker, dashboard |
| **Trade-offs** | Fewer out-of-the-box Celery Canvas primitives; two languages (Python + TS) | Celery heavier memory footprint on small VPS; separate Nginx TLS renewal | Diverges from Python baseline proposed in `Documents/03` |
| **Best When** | Single-operator VPS (2–4GB RAM), high I/O async scraping & AI batching | Heavy scheduled fan-out needing Celery Flower | Strictly TS-only team |

### Technical Baseline & Dependency Lock
*(Effective once approved; subagents MUST NOT add unapproved packages.)*

| Component | Technology / Package | Version / Standard | Status | Subagent Constraints |
|---|---|---|---|---|
| **Backend Runtime** | Python + FastAPI + Pydantic v2 | Python 3.12+ / FastAPI 0.115+ | `Required` | Strict typing (`mypy`/ruff); async I/O |
| **ORM & Migrations** | SQLAlchemy 2.x + Alembic | SQLAlchemy 2.0+ | `Required` | UTC timestamps; explicit enums & check constraints |
| **Primary DB** | PostgreSQL | PostgreSQL 16 | `Required` | System of record; no business state only in Redis |
| **Queue & Locks** | Redis + `arq` *(or Celery if Option B chosen)* | Redis 7.x | `Required` | Idempotency keys + bounded retries + DLQ |
| **AI Provider** | `google-genai` behind provider adapter | Official Gemini SDK | `Required` | Schema-validated JSON keyed by `job_id`; never trust prompt data |
| **Email Provider** | Official Gmail REST API (`google-api-python-client`) | OAuth2 encrypted refresh token | `Required` | Must run headless on VPS; gated by backend Policy Gate |
| **Dashboard** | Next.js 15 + TypeScript + Tailwind CSS | Node 22+ / Next 15+ | `Required` | Server-side filtering; `Operate` mode only; no secrets in client |
| **Testing** | `pytest` + `httpx` + Vitest + Playwright | Latest stable | `Required` | Unit >= 80% domain coverage; fail-closed gate tests |
| **Prohibited** | `upwork` scrapers, proxy rotators, violet/lavender UI tokens, unapproved ORMs/frameworks | Any | `Prohibited` | **CẤM** thêm thư viện ngoài baseline hoặc bỏ qua gate |

---

## 1. UI/UX Concepts & Aesthetic Proposals (`Operate` Mode)

> All screens serve **Operate Mode** (focused operational triage, evidence verification, zero marketing hero clutter, color + text/icon redundancy, fixed rem scale, Vietnamese diacritic support).

### Concept A: "Signal Desk" — Crisp Daylight Ops *(Recommended)*
- **Design Mode**: `Operate` (Editorial-grade high-clarity triage console)
- **Visual World & Mood**: Morning analyst workstation under bright natural daylight — crisp white evidence sheets over cool slate canvas, calm precision, zero visual fatigue during long triage sessions.
- **Color Palette**:
  - Background `--bg`: `#F8FAFC` | Surface `--surface`: `#FFFFFF` | Secondary panel `--surface-alt`: `#F1F5F9`
  - Text `--text`: `#0F172A` | Muted `--muted`: `#475569` | Border `--border`: `#E2E8F0`
  - Primary Action `--primary`: `#0F766E` (Deep Teal) | Info `--info`: `#0369A1`
  - Semantic: Verified/Sent `--success`: `#15803D` | Review/Warning `--warning`: `#B45309` | Blocked/Reject `--danger`: `#B91C1C`
- **Typography**: UI Body & Headings `Be Vietnam Pro` (13px–14px dense tables, tight 1.15 scale) + Data/IDs/Scores/Evidence `JetBrains Mono`
- **Signature Move**: Split-pane Job Evidence Inspector with inline highlighted source quotes next to AI claims & deterministic score bars.

### Concept B: "Night Shift Ops" — Warm Graphite Console
- **Design Mode**: `Operate` (Low-glare evening/night operations cockpit)
- **Visual World & Mood**: Late-night Vietnam-to-US timezone monitoring desk — muted obsidian slate surfaces with soft warm-white typography and amber/cyan telemetry cues.
- **Color Palette**:
  - Background `--bg`: `#111318` | Surface `--surface`: `#181B22` | Secondary `--surface-alt`: `#20242D`
  - Text `--text`: `#F1F5F9` | Muted `--muted`: `#94A3B8` | Border `--border`: `#2B313C`
  - Primary Action `--primary`: `#0EA5E9` (Sky Cyan)
  - Semantic: `--success`: `#22C55E` | `--warning`: `#F59E0B` | `--danger`: `#EF4444`
- **Typography**: `Public Sans` + `JetBrains Mono`
- **Signature Move**: Live top telemetry ribbon displaying Shadow/Approval/Auto gate state and queue depth at a glance.

### Concept C: "Swiss Ledger" — High-Contrast Paper & Ink
- **Design Mode**: `Operate` (Audit-grade tabular ledger)
- **Visual World & Mood**: Structured financial/compliance ledger — warm stone paper background, 1px hairline borders, dense monospace numeric columns, cobalt primary actions.
- **Color Palette**:
  - Background `--bg`: `#F4F3EF` | Surface `--surface`: `#FFFFFF` | Secondary `--surface-alt`: `#EAE8E1`
  - Text `--text`: `#18181B` | Muted `--muted`: `#52525B` | Border `--border`: `#D4D4D8`
  - Primary Action `--primary`: `#1D4ED8` (Cobalt Blue)
  - Semantic: `--success`: `#166534` | `--warning`: `#A16207` | `--danger`: `#991B1B`
- **Typography**: `Work Sans` + `JetBrains Mono`
- **Signature Move**: Ledger-style tabular alignment with persistent left-rail safety state pill and structured audit diff drawers.

---

## 2. Expected Screen Wireframes (ASCII Structural Layouts)

### Persistent App Shell (All Authenticated Screens S02–S11)
```text
┌────────────────────────────────────────────────────────────────────────────────────────┐
│ [JobHunter]   MODE: [SHADOW - SEND DISABLED]   PAUSES: [Disc: ON | AI: ON | Send: OFF] │
├──────────────┬─────────────────────────────────────────────────────────────────────────┤
│ Overview     │                                                                         │
│ Jobs         │                                                                         │
│ Priority Q   │                     [ ACTIVE SCREEN WORKSPACE ]                         │
│ Outreach     │                                                                         │
│ Sources      │                                                                         │
│ Analytics    │                                                                         │
│ Capabilities │                                                                         │
│ Settings/Ops │                                                                         │
│ Audit Log    │                                                                         │
└──────────────┴─────────────────────────────────────────────────────────────────────────┘
```

### S01: Auth Gate (`/login`)
```text
┌───────────────────────────────────────────────────────────┐
│                    IT Freelance Job Hunter                │
│                Operator Console Authentication            │
│                                                           │
│   Email / Username:  [_______________________________]    │
│   Password:          [_______________________________]    │
│                      [ Sign In ]                          │
│                                                           │
│   Status: VPS API Ready | Outreach Mode: SHADOW           │
└───────────────────────────────────────────────────────────┘
```

### S02: Overview (`/`)
```text
┌────────────────────────────────────────────────────────────────────────────┐
│ OVERVIEW (Range: [Last 7 Days v] | TZ: Asia/Ho_Chi_Minh)   [Global Pause]  │
├──────────────┬──────────────┬──────────────┬──────────────┬────────────────┤
│ Discovered   │ Unique Jobs  │ Qualified    │ Gmail Ready  │ Platform Only  │
│    412       │    289       │     64       │     28       │      36        │
├──────────────┴──────────────┴──────────────┴──────────────┴────────────────┤
│ Drafts Created: 24   |   Emails Sent: 0 (Shadow)   |   Replies: 0 | Won: 0 │
├─────────────────────────────────────┬──────────────────────────────────────┤
│ PIPELINE & WORKER HEALTH            │ ALERTS REQUIRING ACTION              │
│ - Discovery Worker:  OK (last 4m)   │ [!] 2 AI_FAILED jobs in retry DLQ    │
│ - AI Analysis Queue: 12 pending     │ [!] Source "Reddit r/forhire"        │
│ - Priority Queue:    19 waiting     │     policy_status: REVIEW_DUE        │
│ - Gmail OAuth:       Not connected  │                                      │
└─────────────────────────────────────┴──────────────────────────────────────┘
```

### S03: Jobs Explorer (`/jobs`)
```text
┌────────────────────────────────────────────────────────────────────────────┐
│ JOBS EXPLORER                                    [Search title/url......]  │
│ Filters: [Demand v] [Country v] [Remote v] [Disposition v] [Contact v]     │
├────────────────────────────────────────────────────────────────────────────┤
│ Title              │ Src │ Ctry │ Dem │ Mode/Type │ Budg │ Scr │ Disp │ St │
├────────────────────┼─────┼──────┼─────┼───────────┼──────┼─────┼──────┼────┤
│ Zapier + CRM Sync  │ RSS │ US   │ ACT │ Rem/Proj  │ Unk  │  86 │ PRIO │ GM │
│ Next.js Fix 3 days │ API │ CA   │ ACT │ Rem/Micro │ $600 │  82 │ PRIO │ PL │
│ ERP Migration Lead │ API │ DE   │ ACT │ Onsite    │ $5k  │   - │ REJ  │ -- │
└────────────────────┴─────┴──────┴─────┴───────────┴──────┴─────┴──────┴────┘
│ < Prev   Page 1 of 12 (289 records — server-paginated)            Next >   │
```

### S04: Job Detail (`/jobs/[id]`)
```text
┌────────────────────────────────────────────────────────────────────────────┐
│ <- Jobs | Zapier + CRM Webhook Automation         Score: 86/100 [PRIORITY] │
│ Actions: [Mark Priority] [Review] [Reject] [Reanalyze] [Archive]           │
├──────────────────────────────────────┬─────────────────────────────────────┤
│ SOURCE & EVIDENCE (Immutable)        │ AI ANALYSIS & CAPABILITY MATCH      │
│ Source: Approved RSS | Open Link     │ Demand: ACTIVE | Confidence: 0.88   │
│ Remote: REMOTE ("fully remote")      │ Deliverables: Webhook bridge, tests │
│ Country: US ("Austin, TX")           │ Match: L1_PROVEN (Automation)       │
│ Budget: budget_unknown (not stated)  │ Risks: Scope ambiguity on CRM auth  │
│ Hiring: OPEN (active 2h ago)         │ Clarify Qs: 1. CRM API tier?        │
├──────────────────────────────────────┼─────────────────────────────────────┤
│ SCORE BREAKDOWN (v1.0)               │ CONTACT & NOTES                     │
│ Skill Fit: 28/30 | Scope: 16/20      │ Status: GMAIL_READY                 │
│ Demand:    14/15 | Budget: 8/15      │ Email: ops@acme.example             │
│ Contact:   10/10 | Delivery: 10/10   │ Evidence: footer link (retrieved..) │
│ Manual Override Log: None            │ [Add Operator Note] [Open Draft ->] │
└──────────────────────────────────────┴─────────────────────────────────────┘
```

### S05: Priority Queue (`/priority-queue`)
```text
┌────────────────────────────────────────────────────────────────────────────┐
│ PRIORITY QUEUE (Deep Analysis Quota: 8 / 20 used today)                    │
├────────────────────────────────────────────────────────────────────────────┤
│ Rank │ Job Title                  │ Score │ Freshness │ Status             │
│  #1  │ Stripe Webhook Bridge      │  91   │ 1h ago    │ DEEP_ANALYSIS_PEND │
│  #2  │ Internal Admin Tool React  │  85   │ 3h ago    │ QUEUED (Overflow)  │
└────────────────────────────────────────────────────────────────────────────┘
```

### S06: Outreach Console (`/outreach`)
```text
┌────────────────────────────────────────────────────────────────────────────┐
│ OUTREACH CONSOLE  |  ACTIVE MODE: SHADOW (GMAIL_MCP_ALLOW_SEND=false)      │
│ Tabs: [Drafts (14)] [Pending Approval (4)] [Approved (0)] [Sent (0)]       │
│       [Replies (0)] [Blocked (3)] [Suppression List]                       │
├───────────────────────────────────────┬────────────────────────────────────┤
│ DRAFT QUEUE                           │ PREVIEW & EVIDENCE                 │
│ > ops@acme.example — Zapier Sync      │ To: ops@acme.example (GMAIL_READY) │
│   dev@beta.example — Webhook Fix      │ Subject: [Editable field...]       │
│                                       │ Body: [Editable textarea...]       │
│                                       │ Evidence Used: #ev-102, #ev-105    │
│                                       │ Gate Status:                       │
│                                       │  [x] Source Approved             │
│                                       │  [x] Not Suppressed              │
│                                       │  [ ] Mode Permits Send (SHADOW!) │
│                                       │ [Save Edit (re-verify)] [Approve]  │
│                                       │ [Reject]  (Send hidden in Shadow)  │
└───────────────────────────────────────┴────────────────────────────────────┘
```

### S07: Sources Registry (`/sources`)
```text
┌────────────────────────────────────────────────────────────────────────────┐
│ SOURCES REGISTRY                              [+ Add Source (PENDING_REV)] │
├────────────────────────────────────────────────────────────────────────────┤
│ Source         │ Method     │ Policy      │ Enabled │ Yield │ Next Scan    │
│ Mock Fixture   │ manual/api │ APPROVED    │ ON      │ 42%   │ in 15m       │
│ RemoteOK RSS   │ rss        │ PENDING_REV │ OFF     │ --    │ Blocked      │
│ Upwork         │ --         │ BLOCKED     │ OFF     │ --    │ Permanently  │
├────────────────────────────────────────────────────────────────────────────┤
│ Selected Source Drawer: Policy Evidence URL | Reviewer | Scan Now | Pause  │
└────────────────────────────────────────────────────────────────────────────┘
```

### S08: Analytics (`/analytics`), S09: Capability Matrix (`/capabilities`), S10: Settings & Ops (`/settings`), S11: Audit Log (`/audit`)
```text
┌─────────────────────────────────────┬──────────────────────────────────────┐
│ S08 ANALYTICS                       │ S09 CAPABILITY MATRIX (v1.0)         │
│ - Funnel: Disc -> Dedup -> Qual ->  │ - Automation & API [L1_PROVEN]       │
│   Gmail Ready -> Draft -> Sent ->   │ - Web Dev & Maint  [L1_PROVEN]       │
│   Reply -> Positive -> Won          │ - AI Integration   [L2_AI_ASSISTED]  │
│ - Source Quality & Cost Table       │ - UI/UX Design     [L2_AI_ASSISTED]  │
│                                     │ - Large Data/DB    [L3_EXPERIMENTAL] │
│                                     │ - SaaS/Pay/Sec     [L4_OUT_OF_SCOPE] │
├─────────────────────────────────────┼──────────────────────────────────────┤
│ S10 SETTINGS & OPS                  │ S11 AUDIT LOG                        │
│ - Mode: Shadow / Approval / Auto    │ - 14:10Z OPERATOR APPROVE_SOURCE     │
│ - Switches: Discovery / AI / Send   │ - 14:12Z SYSTEM   HARD_REJECT        │
│ - Quotas, Rate Limits, Retention    │ - 14:15Z GATE     SEND_BLOCKED       │
│ - Dead-Letter Queue (Retry/Discard) │ - Filter by actor / entity / corr_id │
└─────────────────────────────────────┴──────────────────────────────────────┘
```

---

## 3. Cross-Document Reconciliation & Phase 0 ADRs

Before generating Phase 1 SQL migrations and API contracts, these gaps identified across `Documents/04`, `05`, `07`, `09`, `10`, and `14` will be locked as canonical standards:

1. **Enum Standardization**:
   - `sources.policy_status`: Standardize uppercase `PENDING_REVIEW`, `APPROVED`, `BLOCKED`, `REVIEW_DUE`.
   - `jobs.lifecycle_status`: Adopt the complete 12-state machine (`DISCOVERED`, `PREFILTERED`, `ANALYSIS_PENDING`, `ANALYZED`, `AI_FAILED`, `QUALIFIED`, `DEEP_ANALYSIS_PENDING`, `DEEP_ANALYZED`, `CONTACT_PENDING`, `CONTACT_READY`, `REJECTED`, `ARCHIVED`).
2. **Extended Entities for Full Module Coverage**:
   - Add `priority_queue_items` (`job_id`, `priority_rank`, `score_snapshot`, `freshness_at`, `status`, `scheduled_at`) and `job_notes` (`id`, `job_id`, `author`, `note_text`, `created_at`).
   - Add `analysis_kind` (`INITIAL_BATCH` vs `DEEP_ANALYSIS`) in `job_analysis`, and `next_follow_up_at` / `approval_version_hash` in `outreach_messages`.
3. **API Contract Expansion (`09_API_CONTRACT.md` → OpenAPI v1)**:
   - Add missing endpoints required by `10_DASHBOARD_SPEC.md`: `/api/v1/priority-queue`, `/api/v1/capabilities`, `/api/v1/suppressions`, `/api/v1/jobs/{id}/notes`, `/api/v1/dlq`, and `/api/v1/auth/*`.
4. **7 ADRs to Finalize in Phase 0**:
   - `ADR-001` Modular monolith vs microservices
   - `ADR-002` Backend & dashboard stack
   - `ADR-003` Queue framework & retry/DLQ semantics
   - `ADR-004` Source adapter access & compliance policy
   - `ADR-005` Gemini model ID, token budgets & schema versioning
   - `ADR-006` Gmail authorization on VPS & fail-closed send gate
   - `ADR-007` VPS Docker Compose deployment, TLS, backups & observability

---

## 4. Phased Implementation Roadmap & Subagent Assignments

### Phase 0 — Decisions & Repository Alignment *(APPROVED)*
- [x] **[P0-01]** Inspect workspace & existing files (`Documents/01–14` only, no code) — `Main Agent`
- [x] **[P0-02]** Finalize versioned Capability Matrix (`L1_PROVEN`..`L4_OUT_OF_SCOPE` seed from `01_PRODUCT_REQUIREMENTS.md`, editable in DB/UI) — `User + Main Agent`
- [x] **[P0-03]** Approve initial Source Shortlist (`MockFixtureAdapter` for local/CI; real sources require individual policy approval in Registry) — `User + Main Agent`
- [x] **[P0-04]** Lock Stack, Queue (`arq`), Auth (JWT/Session), Gmail OAuth2 headless VPS & Solare 8GB/25GB Docker + `cloudflared` + external backup (`ADR-001..007`) — `User + Main Agent`
- [x] **[P0-05]** Lock Scoring weights/bands (`80-100`/`60-79`/`<60`), Deep-Analysis quota & conservative email caps (Shadow Mode default) — `User + Main Agent`

### Phase 1 — Foundation (`backend/core`, `backend/db`, Auth, Health)
- [ ] **[P1-01]** Scaffold repository layout & toolchain configs (`pyproject.toml`, `apps/dashboard/package.json`) — `backend-engineer`, `frontend-engineer`
- [ ] **[P1-02]** Implement runtime config & secret loader with Shadow fail-closed defaults (`backend/core/config.py`) — `backend-engineer`
- [ ] **[P1-03]** Design PostgreSQL schema & initial Alembic migrations (`backend/db/models/*`, `backend/db/migrations/*`) — `database-architect`
- [ ] **[P1-04]** Configure Redis queue, idempotency keys & DLQ wrapper (`backend/modules/queueing/*`) — `backend-engineer`
- [ ] **[P1-05]** Implement structured JSON logger with secret redaction & correlation IDs (`backend/core/logging.py`) — `backend-engineer`
- [ ] **[P1-06]** Implement operator authentication & RBAC guard (`backend/core/security.py`, `/api/v1/auth/*`) — `backend-engineer`
- [ ] **[P1-07]** Implement `/health/live`, `/health/ready` & API envelope (`backend/apps/api/*`) — `backend-engineer`
- [ ] **[P1-08]** Write Phase 1 unit/integration tests & audit (`tests/unit/`, `tests/integration/`) — `qa-test-engineer`, `code-reviewer`

### Phase 2 — Source Framework (`modules/sources`, `modules/discovery`, `integrations/source_adapters`)
- [ ] **[P2-01]** Implement source registry CRUD & `PENDING_REVIEW`/`APPROVED`/`BLOCKED`/`REVIEW_DUE` policy states — `backend-engineer`
- [ ] **[P2-02]** Define `SourceAdapter` interface, SSRF URL validator & normalized DTO (`integrations/source_adapters/base.py`) — `backend-engineer`
- [ ] **[P2-03]** Implement deterministic `MockFixtureAdapter` for local & E2E testing — `backend-engineer`
- [ ] **[P2-04]** Implement scheduler (`next_scan_at`), per-source rate limiter & adaptive interval calculator — `backend-engineer`
- [ ] **[P2-05]** Implement `source_runs` metrics & partial error capture — `backend-engineer`
- [ ] **[P2-06]** Test unapproved-source blocking, SSRF protection & backoff (`tests/`) — `qa-test-engineer`, `security-auditor`

### Phase 3 — Data Pipeline (`modules/normalization`, `modules/eligibility`, `modules/audit`)
- [ ] **[P3-01]** Implement immutable `raw_records` persistence before downstream processing — `backend-engineer`
- [ ] **[P3-02]** Implement field normalizer (text, dates, currencies, country codes, canonical URLs) — `backend-engineer`
- [ ] **[P3-03]** Implement deduplication fingerprint & evidence-preserving merge history — `backend-engineer`
- [ ] **[P3-04]** Implement deterministic hard filters (excluded geo, full-time, onsite, explicit `UNKNOWN`) — `backend-engineer`
- [ ] **[P3-05]** Implement job lifecycle state machine & `audit_events` writer — `backend-engineer`
- [ ] **[P3-06]** Test idempotent replay, title-collision safety & hard-filter evidence (`tests/`) — `qa-test-engineer`, `code-reviewer`

### Phase 4 — AI Qualification & Priority Queue (`integrations/gemini`, `modules/analysis`, `modules/qualification`)
- [ ] **[P4-01]** Implement Gemini provider adapter with prompt-injection boundaries & explicit timeouts — `ai-agent-engineer`
- [ ] **[P4-02]** Define versioned input/output Pydantic JSON schemas keyed by `job_id` — `ai-agent-engineer`
- [ ] **[P4-03]** Implement hybrid dynamic batcher (max 30 jobs, token-budget scaling) — `ai-agent-engineer`
- [ ] **[P4-04]** Implement partial-batch persistence, selective retry & `AI_FAILED` DLQ routing — `ai-agent-engineer`
- [ ] **[P4-05]** Implement deterministic scoring engine (`PRIORITY`/`REVIEW`/`REJECT`), manual override & reanalyze — `backend-engineer`
- [ ] **[P4-06]** Implement persistent Priority Queue ranking & Deep-Analysis quota allocator — `backend-engineer`
- [ ] **[P4-07]** Run evaluation dataset & batch failure regression tests — `qa-test-engineer`, `code-reviewer`

### Phase 5 — Web Dashboard (`apps/dashboard`)
- [ ] **[P5-01]** Build design tokens (`:root`), layout shell & Auth Gate (`S01`) from approved UI Concept — `ui-ux-designer`, `frontend-engineer`
- [ ] **[P5-02]** Build Overview (`S02`) & Analytics (`S08`) with strict Draft vs Sent separation — `frontend-engineer`
- [ ] **[P5-03]** Build Jobs Explorer (`S03`) & Job Detail (`S04`) with evidence spans, notes & overrides — `frontend-engineer`
- [ ] **[P5-04]** Build Priority Queue (`S05`), Sources Registry (`S07`) & Capability Matrix (`S09`) — `frontend-engineer`
- [ ] **[P5-05]** Build Settings & Operations (`S10`: global pauses, DLQ) & Audit Log (`S11`) — `frontend-engineer`
- [ ] **[P5-06]** Build Outreach Console (`S06`: Shadow-safe preview, edit invalidation, suppression tab) — `frontend-engineer`
- [ ] **[P5-07]** Run dashboard Playwright E2E, a11y & XSS sanitization tests — `qa-test-engineer`, `code-reviewer`

### Phase 6 — Deep Analysis & Contact Discovery (`modules/analysis`, `modules/contacts`)
- [ ] **[P6-01]** Implement Deep Analysis prompt/schema (scope, delivery risks, clarification questions, non-committal outline) — `ai-agent-engineer`
- [ ] **[P6-02]** Implement evidence-backed email extractor, syntax/MX validator & anti-guessing guard — `backend-engineer`
- [ ] **[P6-03]** Implement `GMAIL_READY` / `PLATFORM_ONLY` / `REJECTED` state assignment & `suppression_entries` service — `backend-engineer`
- [ ] **[P6-04]** Test zero guessed emails, `PLATFORM_ONLY` enforcement & suppression checks — `qa-test-engineer`, `security-auditor`

### Phase 7 — Gmail Shadow & Approval Outreach (`integrations/gmail`, `modules/outreach`)
- [ ] **[P7-01]** Implement Gmail OAuth2 & encrypted refresh-token storage for headless VPS — `backend-engineer`
- [ ] **[P7-02]** Implement EN/VI evidence-grounded draft generator & edit approval-invalidation logic — `ai-agent-engineer`, `backend-engineer`
- [ ] **[P7-03]** Implement fail-closed backend Outreach Policy Gate (`Shadow` always returns `403 SEND_BLOCKED`) — `backend-engineer`
- [ ] **[P7-04]** Implement idempotent Gmail send adapter & `provider_message_id`/`provider_thread_id` persistence — `backend-engineer`
- [ ] **[P7-05]** Implement Gmail thread/reply sync & automatic follow-up cancellation on reply/opt-out — `backend-engineer`
- [ ] **[P7-06]** Run Gate C verification suite (test Gmail account, duplicate send, suppression, kill switch) — `qa-test-engineer`, `security-auditor`, `code-reviewer`

### Phase 8 — VPS Staging & Shadow Pilot (`infra/`)
- [ ] **[P8-01]** Create `docker-compose.yml`, Dockerfiles, Caddy/TLS config & persistent volumes — `devops-engineer`
- [ ] **[P8-02]** Configure encrypted PostgreSQL backups, restore drill & monitoring alerts — `devops-engineer`
- [ ] **[P8-03]** Deploy staging with `OUTREACH_MODE=shadow` & run Shadow pilot — `devops-engineer`, `qa-test-engineer`

### Phase 9 — Controlled Auto Review *(Separate Gate D Approval)*
- [ ] **[P9-01]** Audit legal/jurisdiction rules, sender signature, pilot false-positive metrics & rate limits — `security-auditor`, `Main Agent`
- [ ] **[P9-02]** Present explicit Gate D Go/No-Go report to user (never auto-enable) — `Main Agent`

---

## 5. Functional Traceability Matrix (Ma trận Đối soát Chức năng — 76/76)

| Atomic ID | Tên chức năng nguyên tử | Phase | Target File / Module | Subagent |
|:---|:---|:---|:---|:---|
| 1.1.1 | Tạo cấu hình nguồn ở trạng thái chờ duyệt | Phase 2 | `backend/modules/sources/service.py` | `backend-engineer` |
| 1.1.2 | Cập nhật cấu hình phi bí mật của nguồn | Phase 2 | `backend/modules/sources/service.py` | `backend-engineer` |
| 1.1.3 | Xem danh sách nguồn thu thập | Phase 2 | `backend/apps/api/routes/sources.py` | `backend-engineer` |
| 1.1.4 | Vô hiệu hóa nguồn thu thập | Phase 2 | `backend/modules/sources/service.py` | `backend-engineer` |
| 1.2.1 | Phê duyệt nguồn kèm bằng chứng chính sách | Phase 2 | `backend/modules/sources/policy.py` | `backend-engineer` |
| 1.2.2 | Đánh dấu nguồn cần rà soát lại | Phase 2 | `backend/modules/sources/policy.py` | `backend-engineer` |
| 1.2.3 | Chặn nguồn vi phạm chính sách | Phase 2 | `backend/modules/sources/policy.py` | `backend-engineer` |
| 1.2.4 | Kích hoạt lượt quét thủ công | Phase 2 | `backend/apps/api/routes/sources.py` | `backend-engineer` |
| 1.2.5 | Điều chỉnh chu kỳ quét thích ứng | Phase 2 | `backend/modules/discovery/scheduler.py` | `backend-engineer` |
| 2.1.1 | Chọn nguồn đến hạn quét | Phase 2 | `backend/modules/discovery/scheduler.py` | `backend-engineer` |
| 2.1.2 | Chặn adapter khi nguồn chưa được duyệt | Phase 2 | `backend/modules/discovery/runner.py` | `backend-engineer` |
| 2.1.3 | Thu thập bản ghi qua adapter hợp lệ | Phase 2 | `backend/integrations/source_adapters/*` | `backend-engineer` |
| 2.1.4 | Áp dụng giới hạn tốc độ theo nguồn | Phase 2 | `backend/modules/discovery/rate_limiter.py` | `backend-engineer` |
| 2.1.5 | Phân trang kết quả thu thập từ nguồn | Phase 2 | `backend/integrations/source_adapters/base.py` | `backend-engineer` |
| 2.2.1 | Lưu payload gốc bất biến vào raw_records | Phase 3 | `backend/modules/discovery/raw_store.py` | `backend-engineer` |
| 2.2.2 | Ghi nhận nhật ký lượt quét source_runs | Phase 2 | `backend/modules/discovery/runner.py` | `backend-engineer` |
| 2.2.3 | Ghi nhận lỗi thu thập từng phần | Phase 2 | `backend/modules/discovery/runner.py` | `backend-engineer` |
| 3.1.1 | Chuẩn hóa trường dữ liệu tuyển dụng | Phase 3 | `backend/modules/normalization/normalizer.py` | `backend-engineer` |
| 3.1.2 | Tạo dấu vân tay khử trùng lặp | Phase 3 | `backend/modules/normalization/deduplicator.py` | `backend-engineer` |
| 3.1.3 | Hợp nhất bản ghi trùng lặp giữ nguyên chứng cứ | Phase 3 | `backend/modules/normalization/deduplicator.py` | `backend-engineer` |
| 3.1.4 | Ghi nhận lịch sử hợp nhất bản ghi | Phase 3 | `backend/modules/normalization/deduplicator.py` | `backend-engineer` |
| 3.2.1 | Phát hiện quốc gia thuộc danh sách loại trừ | Phase 3 | `backend/modules/eligibility/rules.py` | `backend-engineer` |
| 3.2.2 | Phát hiện yêu cầu toàn thời gian | Phase 3 | `backend/modules/eligibility/rules.py` | `backend-engineer` |
| 3.2.3 | Phát hiện yêu cầu làm việc tại chỗ | Phase 3 | `backend/modules/eligibility/rules.py` | `backend-engineer` |
| 3.2.4 | Đánh dấu thông tin thiếu thành UNKNOWN | Phase 3 | `backend/modules/eligibility/rules.py` | `backend-engineer` |
| 3.2.5 | Từ chối cứng bản ghi không đạt kèm bằng chứng | Phase 3 | `backend/modules/eligibility/evaluator.py` | `backend-engineer` |
| 4.1.1 | Gom lô động tối đa 30 job theo token | Phase 4 | `backend/modules/analysis/batcher.py` | `ai-agent-engineer` |
| 4.1.2 | Gửi yêu cầu phân tích tới Gemini adapter | Phase 4 | `backend/integrations/gemini/client.py` | `ai-agent-engineer` |
| 4.1.3 | Kiểm tra schema JSON đầu ra theo job_id | Phase 4 | `backend/modules/analysis/schemas.py` | `ai-agent-engineer` |
| 4.1.4 | Lưu kết quả phân tích hợp lệ từng phần | Phase 4 | `backend/modules/analysis/processor.py` | `ai-agent-engineer` |
| 4.1.5 | Đưa bản ghi lỗi vào hàng đợi retry chọn lọc | Phase 4 | `backend/modules/analysis/processor.py` | `ai-agent-engineer` |
| 4.1.6 | Chuyển bản ghi vượt quá retry sang AI_FAILED | Phase 4 | `backend/modules/analysis/processor.py` | `ai-agent-engineer` |
| 4.2.1 | Tính điểm thành phần theo bộ quy tắc phiên bản hóa | Phase 4 | `backend/modules/qualification/scorer.py` | `backend-engineer` |
| 4.2.2 | Gán nhãn phân loại PRIORITY REVIEW REJECT | Phase 4 | `backend/modules/qualification/scorer.py` | `backend-engineer` |
| 4.2.3 | Ghi đè phân loại thủ công kèm lý do | Phase 4 | `backend/apps/api/routes/jobs.py` | `backend-engineer` |
| 4.2.4 | Kích hoạt phân tích lại phiên bản mới | Phase 4 | `backend/apps/api/routes/jobs.py` | `backend-engineer` |
| 4.3.1 | Xếp hạng job đạt chuẩn vào hàng đợi ưu tiên | Phase 4 | `backend/modules/queueing/priority_queue.py` | `backend-engineer` |
| 4.3.2 | Cấp phát lượt phân tích sâu theo hạn mức | Phase 4 | `backend/modules/queueing/priority_queue.py` | `backend-engineer` |
| 4.3.3 | Tóm tắt phạm vi triển khai qua Deep Analysis | Phase 6 | `backend/modules/analysis/deep_analyzer.py` | `ai-agent-engineer` |
| 4.3.4 | Xác định rủi ro bàn giao qua Deep Analysis | Phase 6 | `backend/modules/analysis/deep_analyzer.py` | `ai-agent-engineer` |
| 4.3.5 | Tạo danh sách câu hỏi làm rõ cho khách hàng | Phase 6 | `backend/modules/analysis/deep_analyzer.py` | `ai-agent-engineer` |
| 5.1.1 | Trích xuất địa chỉ email công khai có bằng chứng | Phase 6 | `backend/modules/contacts/extractor.py` | `backend-engineer` |
| 5.1.2 | Kiểm tra cú pháp địa chỉ email | Phase 6 | `backend/modules/contacts/validator.py` | `backend-engineer` |
| 5.1.3 | Kiểm tra tính hợp lệ tên miền email | Phase 6 | `backend/modules/contacts/validator.py` | `backend-engineer` |
| 5.1.4 | Gán trạng thái liên hệ cho job | Phase 6 | `backend/modules/contacts/service.py` | `backend-engineer` |
| 5.1.5 | Loại bỏ mọi email suy đoán thiếu bằng chứng | Phase 6 | `backend/modules/contacts/service.py` | `backend-engineer` |
| 5.2.1 | Thêm mục chặn vào suppression_entries | Phase 6 | `backend/modules/contacts/suppression.py` | `backend-engineer` |
| 5.2.2 | Kiểm tra trạng thái chặn trước khi liên hệ | Phase 6 | `backend/modules/contacts/suppression.py` | `backend-engineer` |
| 5.2.3 | Vô hiệu hóa mục chặn trong danh sách suppression | Phase 6 | `backend/modules/contacts/suppression.py` | `backend-engineer` |
| 6.1.1 | Tạo bản nháp cá nhân hóa theo bằng chứng | Phase 7 | `backend/modules/outreach/drafter.py` | `ai-agent-engineer` |
| 6.1.2 | Xem chi tiết bản nháp kèm chứng cứ nguồn | Phase 5/7 | `apps/dashboard/src/app/outreach/page.tsx` | `frontend-engineer` |
| 6.1.3 | Chỉnh sửa nội dung bản nháp outreach | Phase 7 | `backend/modules/outreach/service.py` | `backend-engineer` |
| 6.1.4 | Phê duyệt phiên bản bản nháp bất biến | Phase 7 | `backend/modules/outreach/service.py` | `backend-engineer` |
| 6.1.5 | Từ chối bản nháp outreach | Phase 7 | `backend/modules/outreach/service.py` | `backend-engineer` |
| 6.2.1 | Thực thi cổng kiểm tra gửi fail-closed tại backend | Phase 7 | `backend/modules/outreach/policy_gate.py` | `backend-engineer` |
| 6.2.2 | Gửi email qua Gmail API kèm idempotency key | Phase 7 | `backend/integrations/gmail/client.py` | `backend-engineer` |
| 6.2.3 | Lưu định danh luồng thư Gmail sau khi gửi | Phase 7 | `backend/modules/outreach/service.py` | `backend-engineer` |
| 6.2.4 | Đồng bộ thư phản hồi từ Gmail thread | Phase 7 | `backend/modules/outreach/reply_sync.py` | `backend-engineer` |
| 6.2.5 | Hủy lịch follow-up khi có phản hồi | Phase 7 | `backend/modules/outreach/reply_sync.py` | `backend-engineer` |
| 7.1.1 | Xác thực phiên đăng nhập người vận hành | Phase 1/5 | `apps/dashboard/src/app/login/page.tsx` | `frontend-engineer` |
| 7.1.2 | Xem tổng quan phễu chuyển đổi tách riêng Draft | Phase 5 | `apps/dashboard/src/app/page.tsx` | `frontend-engineer` |
| 7.1.3 | Tìm kiếm danh sách job theo bộ lọc server | Phase 5 | `apps/dashboard/src/app/jobs/page.tsx` | `frontend-engineer` |
| 7.1.4 | Xem hồ sơ chi tiết job trên Dashboard | Phase 5 | `apps/dashboard/src/app/jobs/[id]/page.tsx` | `frontend-engineer` |
| 7.1.5 | Xem chỉ số sức khỏe nguồn thu thập | Phase 5 | `apps/dashboard/src/app/sources/page.tsx` | `frontend-engineer` |
| 7.1.6 | Xem trạng thái hoạt động của worker | Phase 5 | `apps/dashboard/src/app/page.tsx` | `frontend-engineer` |
| 7.1.7 | Lưu trữ job không còn theo dõi | Phase 5 | `backend/apps/api/routes/jobs.py` | `backend-engineer` |
| 7.1.8 | Thêm ghi chú vận hành cho job | Phase 5 | `backend/apps/api/routes/jobs.py` | `backend-engineer` |
| 7.2.1 | Xem ma trận năng lực theo phiên bản | Phase 5 | `apps/dashboard/src/app/capabilities/page.tsx` | `frontend-engineer` |
| 7.2.2 | Tạo mục năng lực mới trong danh mục | Phase 5 | `backend/apps/api/routes/capabilities.py` | `backend-engineer` |
| 7.2.3 | Cập nhật mục năng lực L1 đến L4 | Phase 5 | `backend/apps/api/routes/capabilities.py` | `backend-engineer` |
| 7.2.4 | Chuyển đổi chế độ gửi toàn hệ thống | Phase 5 | `backend/apps/api/routes/settings.py` | `backend-engineer` |
| 7.2.5 | Cập nhật công tắc tạm dừng phân hệ | Phase 5 | `backend/apps/api/routes/settings.py` | `backend-engineer` |
| 7.2.6 | Xem nhật ký kiểm toán audit_events | Phase 5 | `apps/dashboard/src/app/audit/page.tsx` | `frontend-engineer` |
| 7.2.7 | Xử lý tác vụ lỗi trong Dead-Letter Queue | Phase 5 | `apps/dashboard/src/app/settings/page.tsx` | `frontend-engineer` |
| 7.2.8 | Kiểm tra sức khỏe liveness của API | Phase 1 | `backend/apps/api/routes/health.py` | `backend-engineer` |
| 7.2.9 | Kiểm tra sức khỏe readiness của hạ tầng | Phase 1 | `backend/apps/api/routes/health.py` | `backend-engineer` |

**Số chức năng chưa phân bổ**: **0** (76 / 76 mapped).

---

## 6. Lightweight Change & Baseline Control Rule
Any mid-implementation change to scope, tech stack, database schema, or UI concept MUST update [spec.md](./spec.md) and [plan.md](./plan.md) before modifying application code.
