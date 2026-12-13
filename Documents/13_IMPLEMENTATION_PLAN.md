# 13 — Implementation Plan

## 1. Delivery roadmap

| Phase | Name | Goal | Deliverable |
|---|---|---|---|
| 0 | Decisions & repo inspection | Resolve blockers and inspect existing code | Approved ADRs and repo map |
| 1 | Foundation | Backend, DB, migrations, auth, logging | Running local skeleton |
| 2 | Source framework | Registry, approval gate, adapter interface, mock adapter | Safe source ingestion |
| 3 | Data pipeline | Raw capture, normalization, dedup, hard filters | Reliable normalized jobs |
| 4 | AI qualification | Gemini adapter, batch schema, scoring, priority queue | Explainable qualified jobs |
| 5 | Dashboard | Jobs, evidence, scores, sources, operations | Usable web dashboard |
| 6 | Deep analysis & contacts | Scope/risk analysis and evidence-backed contact extraction | Contact statuses |
| 7 | Gmail Shadow/Approval | Drafts, Gmail sync, approval, suppression, audit | No-send then approved-send workflow |
| 8 | VPS staging | Docker, TLS, backups, monitoring | 24/7 staging service |
| 9 | Controlled Auto review | Validate legal/source/pilot gates | Separate go/no-go decision |

## 2. Detailed task breakdown

### Phase 0 — Decisions & repository inspection
- [ ] **[P0-01] Inspect existing repository and project history**
  - Module/files: repository root, docs, existing integrations.
  - Details: identify reusable code, current stack, secrets exposure and current Gmail guardrails.
  - DoD: repository map and reuse/deprecation notes.
- [ ] **[P0-02] Finalize capability matrix**
  - Details: validate service groups, L1–L4 levels, evidence and limitations.
  - DoD: versioned capability matrix approved by user.
- [ ] **[P0-03] Approve source shortlist**
  - Details: research exact source terms/API/RSS and permitted access.
  - DoD: source registry seeded only with individually approved sources.
- [ ] **[P0-04] Decide stack and queue framework**
  - DoD: ADR records selected backend, frontend, queue, deployment and auth.
- [ ] **[P0-05] Decide scoring and quota thresholds**
  - DoD: score version, bands and quota settings explicitly approved.

**Exit criteria:** no unresolved decision that changes core architecture or compliance; no production credentials in development.

### Phase 1 — Foundation
- [ ] **[P1-01] Create backend project structure**
- [ ] **[P1-02] Configure settings and secret loading**
- [ ] **[P1-03] Configure PostgreSQL and migrations**
- [ ] **[P1-04] Configure Redis and task queue**
- [ ] **[P1-05] Add structured logging and correlation IDs**
- [ ] **[P1-06] Add dashboard authentication and API authorization**
- [ ] **[P1-07] Add health/readiness endpoints**

DoD: clean startup from documented commands; migrations run from empty DB; secrets are not committed; health checks pass.

### Phase 2 — Source framework
- [ ] **[P2-01] Implement source registry and policy states**
- [ ] **[P2-02] Define adapter interface and DTO**
- [ ] **[P2-03] Build deterministic mock adapter**
- [ ] **[P2-04] Implement scheduler and rate-limit handling**
- [ ] **[P2-05] Implement source-run records and metrics**

DoD: unapproved source cannot scan; mock source can ingest fixtures; errors and partial results are recorded.

### Phase 3 — Data pipeline
- [ ] **[P3-01] Implement immutable raw capture**
- [ ] **[P3-02] Implement normalization**
- [ ] **[P3-03] Implement deduplication with evidence preservation**
- [ ] **[P3-04] Implement deterministic eligibility rules**
- [ ] **[P3-05] Add job lifecycle and audit events**

DoD: replaying the same fixture is idempotent; hard-filter reasons are inspectable.

### Phase 4 — AI qualification
- [ ] **[P4-01] Implement Gemini provider adapter**
- [ ] **[P4-02] Define and validate versioned JSON schemas**
- [ ] **[P4-03] Implement dynamic batching (max 30)**
- [ ] **[P4-04] Implement partial-result persistence and selective retry**
- [ ] **[P4-05] Implement score calculation and explainability**
- [ ] **[P4-06] Implement priority queue and deep-analysis quota**

DoD: malformed output cannot corrupt job state; partial batches retry only failed records; score is reproducible from stored inputs and rule version.

### Phase 5 — Dashboard
- [ ] **[P5-01] Build overview and funnel metrics**
- [ ] **[P5-02] Build jobs list and filters**
- [ ] **[P5-03] Build job detail with evidence**
- [ ] **[P5-04] Build source health screen**
- [ ] **[P5-05] Build capability matrix editor**
- [ ] **[P5-06] Build operations and audit screens**

DoD: all key decisions are visible; dashboard remains usable with empty/loading/error states.

### Phase 6 — Deep analysis and contacts
- [ ] **[P6-01] Implement deep analysis prompt/schema**
- [ ] **[P6-02] Implement evidence-backed contact extraction**
- [ ] **[P6-03] Implement Gmail Ready / Platform Only / Rejected**
- [ ] **[P6-04] Implement suppression list**

DoD: no inferred email is accepted; every Gmail-ready contact has traceable evidence.

### Phase 7 — Gmail Shadow/Approval
- [ ] **[P7-01] Implement Gmail OAuth and token storage**
- [ ] **[P7-02] Implement draft generation and preview**
- [ ] **[P7-03] Implement immutable approval/version invalidation**
- [ ] **[P7-04] Implement server-side send policy gate**
- [ ] **[P7-05] Implement Gmail send adapter with idempotency**
- [ ] **[P7-06] Implement reply/thread synchronization**
- [ ] **[P7-07] Implement follow-up cancellation on reply/opt-out**

DoD: Shadow Mode cannot send; Approval Mode requires approval of the exact draft; suppression and duplicate-send tests pass.

### Phase 8 — VPS staging
- [ ] **[P8-01] Create Docker Compose and persistent volumes**
- [ ] **[P8-02] Configure TLS, firewall and deployment secrets**
- [ ] **[P8-03] Configure backups and test restore**
- [ ] **[P8-04] Configure monitoring and alerting**
- [ ] **[P8-05] Run Shadow Mode pilot**

DoD: service recovers from restart; dashboard can be closed without stopping workers; zero external emails during pilot.

### Phase 9 — Controlled Auto review
- [ ] **[P9-01] Review source permissions and current law**
- [ ] **[P9-02] Approve sender identity and signature**
- [ ] **[P9-03] Review pilot quality and false-positive rate**
- [ ] **[P9-04] Approve conservative rate limits and kill switch**
- [ ] **[P9-05] Obtain explicit user go/no-go**

DoD: no automatic sending until all gates are passed and user explicitly approves.

## 3. Implementation discipline

- Build one phase at a time.
- Do not scaffold before repository inspection and stack approval.
- Every phase must update docs and tests.
- Do not build real source adapters before source approval.
- Do not connect production Gmail before Shadow Mode and policy tests pass.
- Do not enable Controlled Auto as part of a routine deployment.
