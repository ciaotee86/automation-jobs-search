# 02 — Functional Specification

## 1. Module map

| ID | Module | Responsibility |
|---|---|---|
| F01 | Source Registry | Configure sources, access method, policy status and scan schedule |
| F02 | Discovery | Retrieve candidate jobs/signals from enabled sources |
| F03 | Normalization & Deduplication | Normalize fields, canonicalize URLs and merge duplicates |
| F04 | Eligibility Pre-filter | Apply deterministic geography, remote, contract and exclusion rules |
| F05 | AI Analysis | Extract requirements, classify demand and map to services |
| F06 | Qualification & Scoring | Apply capability fit, evidence-based score and disposition |
| F07 | Queue & Quota | Schedule deeper review without losing eligible overflow |
| F08 | Deep Analysis | Resolve ambiguity, risks, scope and recommended next action |
| F09 | Contact Discovery | Find only publicly supplied/authorized business contact evidence |
| F10 | Gmail Outreach | Generate drafts, approve, send under policy and process replies |
| F11 | Dashboard & Reporting | Search, review, edit, approve, monitor and report |
| F12 | Operations & Governance | Audit, retries, monitoring, suppression, retention and admin controls |

## 2. Functional requirements

### F01 — Source Registry
- F01.01 Create/update/disable a source configuration.
- F01.02 Store source type, base URL, country/language coverage and supported access method.
- F01.03 Store policy review status, evidence URL, reviewer and review date.
- F01.04 Store scan interval, last attempt, last success and next scan time.
- F01.05 Prevent scanning when policy status is not `APPROVED`.
- F01.06 Support source health and adaptive scheduling.

### F02 — Discovery
- F02.01 Run a source adapter using its approved access method.
- F02.02 Capture source-native ID, URL, title, description, location, dates and metadata when available.
- F02.03 Preserve retrieval timestamp and source provenance.
- F02.04 Persist raw payload before AI processing.
- F02.05 Record partial failures without discarding successful records.
- F02.06 Respect source-specific rate limits and pagination.

### F03 — Normalization & Deduplication
- F03.01 Normalize whitespace, dates, currencies, country names and URLs.
- F03.02 Generate a stable deduplication fingerprint.
- F03.03 Prefer source-native ID; fall back to canonical URL and content similarity.
- F03.04 Preserve source variants and all evidence links.
- F03.05 Never merge records solely because titles are similar.
- F03.06 Keep duplicate/merge audit history.

### F04 — Eligibility Pre-filter
- F04.01 Detect excluded country/region using explicit evidence.
- F04.02 Detect full-time employment, onsite, relocation and travel requirements.
- F04.03 Detect freelance/contract/project/part-time signals.
- F04.04 Identify missing/ambiguous fields as `UNKNOWN`, not false certainty.
- F04.05 Apply hard rejection rules before expensive AI qualification.
- F04.06 Record every rule and evidence that caused a rejection.

### F05 — AI Analysis
- F05.01 Classify Active vs Potential Demand.
- F05.02 Extract tasks, required skills, deliverables, duration, budget and constraints.
- F05.03 Identify source evidence spans for material claims.
- F05.04 Map requirements to service catalog and capability matrix.
- F05.05 Return structured JSON matching the schema in document 07.
- F05.06 Mark uncertainty and missing information explicitly.
- F05.07 Never invent budget, client identity, deadline or contact details.

### F06 — Qualification & Scoring
- F06.01 Apply deterministic hard filters.
- F06.02 Calculate transparent component scores.
- F06.03 Produce `PRIORITY`, `REVIEW` or `REJECT`.
- F06.04 Store score version and rule version.
- F06.05 Explain the disposition in concise evidence-linked reasons.
- F06.06 Permit manual override with actor, reason and timestamp.

### F07 — Queue & Quota
- F07.01 Separate discovery, pre-filter, qualification and deep-analysis queues.
- F07.02 Enforce configurable deep-analysis quota.
- F07.03 Keep qualified overflow in a persistent Priority Queue.
- F07.04 Rank overflow by score, evidence confidence and freshness.
- F07.05 Retry transient failures with bounded backoff.
- F07.06 Prevent duplicate concurrent processing of the same job/version.

### F08 — Deep Analysis
- F08.01 Summarize deliverables and likely implementation scope.
- F08.02 Identify skill gaps, delivery risks and hidden dependencies.
- F08.03 Recommend pursue / review / reject.
- F08.04 Identify clarification questions.
- F08.05 Produce a draft proposal outline only; do not make commitments.
- F08.06 Preserve model, prompt and analysis version.

### F09 — Contact Discovery
- F09.01 Extract explicitly published contact emails from permitted evidence.
- F09.02 Record source URL, page/section evidence and retrieval time.
- F09.03 Validate syntax and domain plausibility; do not claim mailbox deliverability without verification.
- F09.04 Assign `GMAIL_READY`, `PLATFORM_ONLY` or `REJECTED`.
- F09.05 Never guess email patterns or enrich with prohibited personal data.
- F09.06 Respect opt-out and suppression records.

### F10 — Gmail Outreach
- F10.01 Generate personalized English or Vietnamese drafts.
- F10.02 Ground personalization in stored evidence.
- F10.03 Use approved sender identity and signature.
- F10.04 Start with Shadow Mode; no send operation is available in that mode.
- F10.05 Approval Mode requires explicit user approval per message.
- F10.06 Controlled Auto Mode sends only records meeting all policy gates.
- F10.07 Store Gmail message/thread IDs and sent timestamp.
- F10.08 Stop follow-ups on reply, rejection or opt-out.
- F10.09 Enforce daily/domain limits and global kill switch.

### F11 — Dashboard & Reporting
- F11.01 Search/filter jobs and signals.
- F11.02 Show source evidence and qualification reasons.
- F11.03 Support manual disposition and notes.
- F11.04 Show contact status and draft preview.
- F11.05 Support approve/reject draft actions.
- F11.06 Show sending mode and send gate status.
- F11.07 Show source health, worker health and processing failures.
- F11.08 Show funnel metrics with draft/sent separation.

### F12 — Operations & Governance
- F12.01 Audit every material state transition and send action.
- F12.02 Provide global pause for discovery, AI processing and email sending independently.
- F12.03 Manage retry/dead-letter queues.
- F12.04 Manage suppression list and opt-out events.
- F12.05 Support backup, restore and retention policy.
- F12.06 Alert on repeated source/API failures, quota exhaustion and unusual send volume.
- F12.07 Keep secrets out of database records, logs and dashboard payloads.

## 3. Cross-cutting rules

- All external data is untrusted input.
- Every AI output must reference an existing internal record and schema version.
- Every asynchronous task must be idempotent.
- State changes must be transactional where possible.
- External API calls must have timeout, retry policy and rate limit.
- Manual overrides must never erase the original automated decision.
