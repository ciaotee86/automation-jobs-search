# IT Freelance Job Hunter — Implementation Documentation

**Version:** 1.0  
**Date:** 2026-12-13  
**Status:** Implementation baseline — not yet authorization to deploy or enable automatic sending.

## Purpose

This documentation converts the project specification into an implementation-oriented package for a developer or AI coding agent. It defines module boundaries, data contracts, workflows, persistence, safety gates, testing, deployment and phased delivery.

## How to read this package

1. `01_PRODUCT_REQUIREMENTS.md` — goals, scope, constraints and acceptance outcomes.
2. `02_FUNCTIONAL_SPEC.md` — functional modules and atomic requirements.
3. `03_ARCHITECTURE.md` — runtime components and proposed technology baseline.
4. `04_DATA_MODEL.md` — entities, relationships, fields and state values.
5. `05_WORKFLOWS.md` — end-to-end processing and state transitions.
6. `06_SOURCE_INTEGRATION_AND_COMPLIANCE.md` — source onboarding, permitted access and monitoring.
7. `07_AI_ANALYSIS_AND_BATCHING.md` — Gemini processing contract and batch/retry rules.
8. `08_CONTACT_AND_EMAIL_AUTOMATION.md` — contact qualification, draft/send controls and reply handling.
9. `09_API_CONTRACT.md` — proposed internal REST API.
10. `10_DASHBOARD_SPEC.md` — screens, actions and metrics.
11. `11_TEST_STRATEGY.md` — test layers, scenarios and release gates.
12. `12_DEPLOYMENT_AND_OPERATIONS.md` — VPS, Docker, secrets, backup and observability.
13. `13_IMPLEMENTATION_PLAN.md` — ordered implementation tasks and exit criteria.
14. `14_DECISIONS_AND_OPEN_QUESTIONS.md` — confirmed decisions, proposals and unresolved items.

## Decision labels

- **CONFIRMED** — explicitly selected or constrained by the user.
- **PROPOSED** — engineering recommendation; can be changed after review.
- **OPEN** — must be decided or verified before the affected feature is enabled.

Do not silently convert PROPOSED or OPEN items into user-approved requirements.

## Non-negotiable safety defaults

- Start in **Shadow Mode**: discover, qualify and draft; do not send.
- `GMAIL_MCP_ALLOW_SEND=false` (or equivalent application-level send gate) remains the default.
- No source is enabled until its terms, API/RSS availability, robots/access rules and automation policy have been reviewed.
- Upwork is excluded from automated scraping.
- Never guess email addresses or bypass platform-only contact rules.
- No email is sent without a valid contact, eligibility checks, suppression-list check, rate-limit check and the current sending mode permitting it.
- Preserve raw source evidence and provenance; AI output must not overwrite source facts.
- No code/scaffold/deployment is authorized merely by this documentation.

## Proposed baseline stack (not a user-finalized choice)

- Backend: Python + FastAPI, modular monolith.
- Database: PostgreSQL.
- Queue/cache: Redis + a Python worker framework (exact framework OPEN).
- Dashboard: separate web client (React/Next.js is a reasonable fit, subject to approval).
- Runtime: Docker Compose on a VPS.
- AI: Gemini API behind a provider adapter.
- Email: Gmail API behind a provider adapter.
- Migrations: Alembic or equivalent.
- Observability: structured JSON logs, health checks and error monitoring.

The stack is a proposal, not a binding decision. Prefer existing project assets if this is an extension of an existing repository.

## Global definition of done

A feature is not complete because code compiles. It must have:
- documented inputs, outputs and state changes;
- validation and failure handling;
- automated tests for normal, boundary and failure cases;
- logs/metrics where operationally important;
- authorization and audit behavior where it changes data or sends messages;
- updated docs and migration scripts where applicable.
