# 12 — Deployment & Operations

## 1. Deployment target

**CONFIRMED direction:** backend and workers run continuously on a VPS; user operates through a browser dashboard. The user's PC is not required to remain on.

**PROPOSED:** Docker Compose deployment with API, scheduler, worker, PostgreSQL, Redis and reverse proxy.

## 2. Environments

- `local`: developer machine, fake source adapters and mock providers.
- `staging`: VPS or isolated environment, test database and Gmail test account.
- `production`: real approved sources and production Gmail account.

Never point development tests at production Gmail or production data by default.

## 3. Container services

Proposed services:
- `api`
- `scheduler`
- `worker-discovery`
- `worker-analysis`
- `worker-outreach`
- `dashboard`
- `postgres`
- `redis`
- `proxy`

Initial deployment may combine worker roles to reduce resource use, provided queue isolation and concurrency remain configurable.

## 4. Configuration and secrets

Provide `.env.example` with names only. Secrets must be supplied through protected environment variables or a secret manager.

Expected configuration groups:
- database URL;
- Redis URL;
- Gemini API key and model ID;
- Gmail OAuth client configuration and refresh-token storage;
- dashboard auth secret;
- allowed origins;
- timezone;
- queue concurrency;
- source rate limits;
- sending mode and send gate;
- global pause flags.

Do not commit `.env`, tokens, service-account files or credentials.

## 5. Email safety configuration

Default:
```env
OUTREACH_MODE=shadow
GMAIL_MCP_ALLOW_SEND=false
OUTREACH_GLOBAL_PAUSE=true
```

The application must enforce these gates in backend policy code, not merely hide a frontend button. Fail closed if the setting cannot be read.

## 6. Health and monitoring

Expose:
- liveness endpoint;
- readiness endpoint;
- DB connectivity;
- Redis connectivity;
- worker heartbeat;
- last successful source run;
- queue depth and dead-letter count.

Structured logs should include timestamp, level, service, correlation ID, task ID and entity ID. Redact credentials and sensitive message content.

## 7. Backup and recovery

- Automated PostgreSQL backups.
- Encrypt backups at rest and in transit.
- Keep backup retention configurable.
- Test restore periodically.
- Define recovery point and recovery time objectives before production.
- Redis queue should be configured for persistence appropriate to the selected broker; business state remains in PostgreSQL.

## 8. Deployment sequence

1. Provision VPS and firewall.
2. Install Docker/Compose and configure non-root deployment user.
3. Configure DNS and TLS.
4. Deploy database and Redis with persistent volumes.
5. Apply migrations.
6. Deploy API, scheduler and workers with sending disabled.
7. Deploy dashboard and authenticate.
8. Run health checks and backup test.
9. Enable only individually approved source adapters.
10. Run Shadow Mode pilot.
11. Do not enable sending without separate Gate D approval.

## 9. Operational runbooks

Document procedures for:
- source adapter failure;
- Gemini quota exhaustion;
- Gmail OAuth expiry/revocation;
- queue backlog;
- worker crash/restart;
- DB backup restore;
- accidental duplicate draft/send;
- emergency global pause;
- suspected credential exposure.
