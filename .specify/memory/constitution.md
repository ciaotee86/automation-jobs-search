<!--
Sync Impact Report:
- Version: 0.0.0 -> 1.0.0 (Initial ratification from Documents/01..14 baseline)
- Modified principles: Initial creation
- Added sections: Core Principles (I-VIII), Safety & Compliance Gates, Governance
- Removed sections: None
- Follow-up TODOs: Confirm exact stack/queue/model ADRs in Phase 0 before Phase 1 scaffolding
-->

# IT Freelance Job Hunter — Project Constitution

**Version:** 1.0.0  
**Ratification Date:** 2026-12-13  
**Last Amended Date:** 2026-12-13  
**Source Baseline:** `Documents/README.md` and `Documents/01`–`14`

---

## Core Principles

### I. Safety-First Outreach & Fail-Closed Send Gate
All email outreach MUST start in **Shadow Mode** (`OUTREACH_MODE=shadow`, `GMAIL_MCP_ALLOW_SEND=false`, `OUTREACH_GLOBAL_PAUSE=true`). Send enforcement MUST live in backend policy gates that fail closed whenever configuration cannot be read or verified. Draft creation MUST NEVER be counted as a sent email, and **Controlled Auto Mode** MUST remain disabled until explicit user Gate D approval after Shadow and Approval pilot verification.

### II. Permitted Sources & Anti-Circumvention
No source adapter may execute automatically unless its source record has `policy_status = APPROVED` and `enabled = true`. Automated scraping of Upwork is strictly prohibited. The system MUST NEVER bypass logins, CAPTCHAs, paywalls, rate limits, or platform-only messaging restrictions, nor rotate proxies/accounts to evade limits.

### III. Evidence-First Provenance & AI Boundaries
Immutable `raw_records` MUST be persisted before any AI processing. `job_evidence` MUST remain separated from normalized fields and AI outputs. AI may extract, classify, summarize, and propose outlines keyed strictly by `job_id`, but MUST NEVER overwrite source facts, invent budgets/client identities/emails/hiring statuses, decide legal eligibility alone, or make price/milestone/timeline commitments. Missing data MUST be recorded explicitly as `UNKNOWN` or `budget_unknown`.

### IV. Evidence-Backed Contact Discipline
Gmail is the sole outreach channel. The system MUST NEVER guess email addresses from names/domains or send probe emails to verify deliverability. Listings lacking permitted email evidence MUST remain `PLATFORM_ONLY` with zero Gmail draft/send actions. Active `suppression_entries` MUST be checked before every outreach action, and opt-outs MUST immediately halt future outreach and follow-ups.

### V. Human-Accountable Capability & Eligibility Policy
Work eligibility is constrained to remote short-term freelance/contract/project/part-time opportunities deliverable from Vietnam across approved markets (US, Canada, Australia, Europe, Vietnam; excluding India, Middle East, Japan) in English or Vietnamese. Capability matching MUST rely on a versioned, user-editable matrix (`L1_PROVEN` through `L4_OUT_OF_SCOPE`), and AI output MUST NEVER silently upgrade capability levels or override manual overrides.

### VI. Reliability, Idempotency & Auditability
Every asynchronous job and send operation MUST use idempotency keys, bounded retries with exponential backoff and jitter, and dead-letter routing upon exhaustion. Material state transitions, approvals, overrides, and policy changes MUST be recorded in `audit_events` with actor, reason, correlation ID, and timestamp (stored in UTC, rendered in `Asia/Ho_Chi_Minh`).

### VII. Secret Hygiene & Prompt-Injection Defense
Secrets, OAuth refresh tokens, and API keys MUST be injected at runtime and MUST NEVER appear in PostgreSQL business tables, routine logs, AI prompts, or dashboard responses. All external job content MUST be treated as untrusted data with explicit XSS sanitization on the dashboard and prompt-injection isolation in AI requests.

### VIII. Decision Label Integrity & Phased Discipline
Documentation labels (`CONFIRMED`, `PROPOSED`, `OPEN`) MUST be respected strictly; no `PROPOSED` or `OPEN` choice may be silently treated as user-approved. Implementation proceeds strictly phase-by-phase (Phase 0 → Phase 9) with automated unit, contract, integration, and E2E tests plus independent review before advancing release gates.

---

## Governance

- **Superseding Authority**: This constitution governs all specifications, plans, tasks, and code across `specs/` and future application modules.
- **Amendment Policy**: Amendments require an explicit version bump (`MAJOR` for principle removal/incompatible change, `MINOR` for new principles/gates, `PATCH` for clarifications), updated `Last Amended Date`, and user confirmation when modifying `CONFIRMED` constraints or safety gates.
- **Compliance Verification**: Every PR/phase gate MUST verify Shadow/Approval defaults, source approval checks, raw-before-AI persistence, suppression checks, and secret redaction.
