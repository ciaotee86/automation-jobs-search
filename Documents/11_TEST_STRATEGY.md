# 11 — Test Strategy & Release Gates

## 1. Test layers

### Unit tests
- normalization and canonical URL functions;
- deduplication fingerprint;
- country/remote/contract eligibility rules;
- score calculations;
- capability mapping;
- email policy gate;
- suppression checks;
- adaptive schedule calculation.

### Contract tests
- source adapter DTO validation;
- Gemini input/output schema;
- Gmail API adapter request/response mapping;
- internal API response/error envelopes.

### Integration tests
- PostgreSQL transactions and migrations;
- Redis queue persistence/retries;
- worker idempotency;
- raw capture through qualification;
- draft creation and approval flow;
- Gmail sync using a test account.

### End-to-end tests
- candidate listing to dashboard;
- candidate to draft in Shadow Mode;
- approval and send in a controlled test environment;
- reply detected and follow-up stopped;
- source disabled when policy status changes.

## 2. Critical scenarios

1. Source not approved → scan is blocked.
2. Source rate limit reached → adapter backs off.
3. Duplicate listing → one canonical job with multiple evidence records.
4. Same title but different client/project → not incorrectly merged.
5. Country missing → unknown, not assumed eligible.
6. Remote requirement missing → unknown, not assumed remote.
7. Full-time or onsite requirement → hard reject.
8. Budget missing → `budget_unknown`, not invented.
9. AI returns malformed JSON → validation failure and bounded retry.
10. AI returns partial batch → valid items persist; only missing items retry.
11. AI returns unknown `job_id` → reject that output.
12. AI prompt injection in listing → no system behavior change.
13. Contact email guessed by model → reject because no evidence.
14. Contact is Platform Only → no Gmail draft/send.
15. Shadow Mode → send endpoint always blocked.
16. Draft edited after approval → approval invalidated.
17. Suppressed email → send blocked.
18. Duplicate send request → idempotency prevents second send.
19. Reply detected → follow-up cancelled.
20. Worker restart → queued/persisted work recovers.
21. Dashboard unavailable → workers continue.
22. Secret value → never appears in logs/API responses.

## 3. Evaluation dataset

Create a fixed, versioned test set of representative records:
- valid active demand;
- valid potential demand;
- excluded geography;
- onsite/full-time;
- ambiguous remote status;
- unknown budget;
- stale/closed job;
- platform-only contact;
- misleading or prompt-injection content;
- long job descriptions.

Human-review expected outputs. Track precision/recall for hard filters and quality of AI extraction. Do not optimize only for the number of jobs accepted.

## 4. Release gates

### Gate A — Local development
- migrations apply from clean DB;
- unit and contract tests pass;
- no real email send path enabled.

### Gate B — Shadow pilot
- source policies reviewed;
- raw records persisted;
- AI schema validation and retry proven;
- dashboard displays evidence and failure states;
- zero external emails sent.

### Gate C — Approval Mode
- test Gmail account authorization;
- exact-draft approval and audit proven;
- suppression, duplicate-send and kill switch tested;
- user manually approves each send.

### Gate D — Controlled Auto
Requires separate explicit user approval after reviewing:
- source compliance;
- sender identity/signature;
- jurisdiction-specific email rules;
- rate limits and opt-out;
- capability/service claims;
- pilot quality and error metrics.

Automatic sending must remain disabled until Gate D is explicitly approved.
