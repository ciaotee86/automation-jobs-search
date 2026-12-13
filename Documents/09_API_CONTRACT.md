# 09 — Proposed Internal API Contract

**Status:** PROPOSED. Final route naming and auth mechanism are implementation decisions to review before coding.

Base path: `/api/v1`

## 1. Sources

- `GET /sources` — list source configurations.
- `POST /sources` — create source in `PENDING_REVIEW`.
- `PATCH /sources/{id}` — update non-secret configuration.
- `POST /sources/{id}/approve` — approve with evidence and actor.
- `POST /sources/{id}/pause` — pause source.
- `POST /sources/{id}/scan` — enqueue a manual scan if approved.
- `GET /sources/{id}/runs` — scan history.

## 2. Jobs

- `GET /jobs` — paginated/filterable list.
- `GET /jobs/{id}` — job detail, evidence, score and analysis.
- `PATCH /jobs/{id}/disposition` — manual override with required reason.
- `POST /jobs/{id}/reanalyze` — enqueue new analysis version.
- `POST /jobs/{id}/archive` — archive record.

Suggested query filters: `status`, `disposition`, `demand_type`, `country`, `remote_status`, `engagement_type`, `contact_status`, `source_id`, `min_score`, `max_score`, `created_after`, `created_before`.

## 3. Contacts and outreach

- `GET /jobs/{id}/contacts`
- `POST /jobs/{id}/contacts/{contact_id}/validate`
- `GET /outreach/drafts`
- `GET /outreach/drafts/{id}`
- `PATCH /outreach/drafts/{id}` — editing invalidates prior approval.
- `POST /outreach/drafts/{id}/approve`
- `POST /outreach/drafts/{id}/reject`
- `POST /outreach/drafts/{id}/send` — must enforce server-side policy gate.
- `POST /outreach/pause`
- `GET /outreach/events`

The send endpoint must not be exposed as a bypass around sending-mode checks. In Shadow Mode it must always return a blocked response.

## 4. Dashboard and operations

- `GET /dashboard/summary`
- `GET /dashboard/funnel`
- `GET /dashboard/source-health`
- `GET /dashboard/worker-health`
- `GET /settings`
- `PATCH /settings` — privileged and audited.
- `GET /audit-events`
- `GET /health/live`
- `GET /health/ready`

## 5. Response envelope

Success:
```json
{
  "data": {},
  "meta": {"request_id": "uuid"}
}
```

Error:
```json
{
  "error": {
    "code": "SEND_BLOCKED",
    "message": "Sending is disabled in Shadow Mode.",
    "details": {}
  },
  "meta": {"request_id": "uuid"}
}
```

## 6. API requirements

- Validate all inputs with explicit schemas.
- Use pagination; cap page size.
- Enforce authorization on every endpoint.
- Use idempotency keys for actions that enqueue work or send email.
- Return stable error codes.
- Never expose secrets or internal stack traces.
- Add OpenAPI documentation.
