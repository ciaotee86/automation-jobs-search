# 03 — System Architecture

## 1. Architecture decision

**PROPOSED:** modular monolith backend with independently scalable worker processes. Do not begin with microservices. The domain boundaries are separate modules/packages, but they share one deployable backend and PostgreSQL database initially.

This reduces operational complexity for a single-user/small-volume system while preserving clean boundaries.

## 2. Logical architecture

```mermaid
flowchart TD
    A["Approved Source Adapters"] --> B["Discovery Scheduler"]
    B --> C["Raw Capture Store"]
    C --> D["Normalization and Deduplication"]
    D --> E["Deterministic Eligibility Filter"]
    E --> F["AI Analysis Worker"]
    F --> G["Qualification and Scoring"]
    G --> H["Priority Queue"]
    H --> I["Deep Analysis Worker"]
    I --> J["Contact Discovery"]
    J --> K["Outreach Policy Gate"]
    K --> L["Gmail Draft and Send Adapter"]
    M["Web Dashboard"] --> N["Backend REST API"]
    N --> O["Application Services"]
    O --> P["PostgreSQL"]
    O --> Q["Redis Queue"]
    Q --> B
    Q --> F
    Q --> I
    Q --> J
    Q --> L
    O --> R["Audit and Metrics"]
```

## 3. Runtime components

### API server
- Authenticates dashboard sessions.
- Exposes REST endpoints.
- Validates input and authorization.
- Calls application services; does not perform long-running scans inline.

### Scheduler
- Determines due sources from `next_scan_at`.
- Enqueues scan jobs only for approved and enabled sources.
- Applies adaptive monitoring rules.

### Workers
Separate worker queues or task types for:
- source discovery;
- normalization/deduplication;
- AI analysis;
- deep analysis/contact discovery;
- Gmail synchronization and sending.

### PostgreSQL
System of record for jobs, sources, evidence, decisions, contacts, outreach, audit and configuration.

### Redis
Queue broker, short-lived locks and rate-limit counters. Do not use Redis as the only persistence layer for business records.

### Dashboard
Separate web client. It must not contain source credentials, Gemini keys or Gmail refresh tokens.

## 4. Proposed technology baseline

| Layer | Proposed choice | Status |
|---|---|---|
| Backend | Python + FastAPI | PROPOSED |
| DB | PostgreSQL | PROPOSED |
| Queue | Redis + Celery/RQ/Arq (choose one) | OPEN |
| Dashboard | React/Next.js | PROPOSED |
| Deployment | Docker Compose on VPS | CONFIRMED direction; exact config OPEN |
| AI | Gemini API adapter | CONFIRMED provider direction; exact model/config OPEN |
| Email | Gmail API adapter | CONFIRMED channel direction |
| Migrations | Alembic | PROPOSED |
| Reverse proxy | Caddy or Nginx | OPEN |

Do not introduce Kubernetes or microservices without a demonstrated need.

## 5. Suggested repository structure

```text
job-hunter/
  apps/
    api/
    dashboard/
    worker/
  backend/
    core/                 # config, logging, errors, security
    modules/
      sources/
      discovery/
      normalization/
      eligibility/
      analysis/
      qualification/
      queueing/
      contacts/
      outreach/
      reporting/
      audit/
    integrations/
      gemini/
      gmail/
      source_adapters/
    db/
      models/
      migrations/
      repositories/
    tests/
  docs/
  infra/
    docker/
    scripts/
  .env.example
  docker-compose.yml
  README.md
```

This is a proposed layout; inspect an existing repository before creating or restructuring files.

## 6. Module dependency rules

- Domain modules must not import dashboard code.
- Source adapters return normalized adapter DTOs; they do not write arbitrary business state directly.
- AI provider adapters handle transport only; domain validation belongs in application/domain services.
- Gmail adapter cannot decide whether a message is allowed to send. It only executes after the outreach policy gate authorizes the action.
- Dashboard calls API endpoints; it never connects directly to PostgreSQL or Redis.
- Audit events are emitted by application services for consequential actions.

## 7. Reliability requirements

- Use idempotency keys for queue tasks.
- Use bounded retries with exponential backoff and jitter.
- Route exhausted tasks to a dead-letter queue.
- Use DB transactions for state transitions and outbox-style dispatch where needed.
- External API timeouts must be explicit.
- A worker restart must not lose persisted work.
- Dashboard downtime must not stop background processing.

## 8. Security boundaries

- Secrets are injected at runtime.
- Encrypt sensitive tokens at rest or use a secret manager.
- Restrict dashboard access; use strong authentication.
- Use least-privilege DB and service accounts.
- Protect against SSRF when fetching URLs.
- Validate URL schemes and destination hosts; block private/internal IP ranges.
- Sanitize rendered source content to prevent XSS.
- Keep full email body and contact details out of routine logs.
