# 04 — Data Model

## 1. Principles

- PostgreSQL is the source of truth.
- Preserve original source payloads and evidence separately from normalized fields.
- Store timestamps in UTC; render in the user's configured timezone (`Asia/Ho_Chi_Minh`).
- Use UUID primary keys unless an external identifier is explicitly needed.
- Prefer explicit enum/check constraints for controlled states.
- Version scoring rules, prompts and AI schemas.

## 2. Core entities

### `sources`
| Field | Type | Notes |
|---|---|---|
| id | UUID | PK |
| name | text | Human-readable source name |
| source_type | text | marketplace, job_board, community, company_site, rfp |
| base_url | text | Source root |
| access_method | text | official_api, rss, public_web, manual_import |
| policy_status | enum | pending, approved, blocked, review_due |
| policy_evidence_url | text | Evidence for approval |
| policy_reviewed_at | timestamptz | Review timestamp |
| enabled | boolean | Must be false unless approved |
| scan_interval_seconds | integer | Adaptive schedule |
| last_attempt_at | timestamptz | |
| last_success_at | timestamptz | |
| next_scan_at | timestamptz | |
| health_status | text | healthy, degraded, failed, paused |
| config_json | jsonb | Adapter-specific non-secret config |

### `source_runs`
`id`, `source_id`, `started_at`, `finished_at`, `status`, `records_seen`, `records_created`, `records_updated`, `error_code`, `error_summary`, `request_metadata_json`.

### `raw_records`
`id`, `source_id`, `source_run_id`, `external_id`, `source_url`, `retrieved_at`, `content_hash`, `payload_json`, `payload_text`, `retention_expires_at`.

Raw data is immutable except for retention/deletion workflows. Store only data permitted by source policy.

### `jobs`
| Field | Type | Notes |
|---|---|---|
| id | UUID | Internal stable ID |
| primary_source_id | UUID | FK sources |
| external_id | text | Nullable |
| canonical_url | text | |
| title | text | |
| description | text | Normalized description |
| demand_type | enum | active, potential, unknown |
| country_code | char(2) | Nullable if unknown |
| location_text | text | |
| remote_status | enum | remote, hybrid, onsite, unknown |
| engagement_type | enum | freelance, contract, project, part_time, full_time, unknown |
| duration_min_days | integer | Nullable |
| duration_max_days | integer | Nullable |
| budget_min | numeric | Nullable |
| budget_max | numeric | Nullable |
| budget_currency | char(3) | Nullable |
| budget_status | enum | known, unknown, not_applicable |
| posted_at | timestamptz | Nullable |
| last_activity_at | timestamptz | Nullable |
| last_verified_at | timestamptz | Nullable |
| hiring_status | enum | open, closed, filled, awarded, delisted, unknown |
| availability_confidence | numeric | 0..1 |
| lifecycle_status | enum | discovered, prefiltered, analyzed, qualified, rejected, archived |
| dedupe_fingerprint | text | Unique/indexed |
| created_at / updated_at | timestamptz | |

### `job_evidence`
`id`, `job_id`, `raw_record_id`, `evidence_type`, `field_name`, `quoted_text`, `source_url`, `observed_at`, `confidence`.

Evidence types include `location`, `remote_requirement`, `contract_type`, `budget`, `deadline`, `hiring_status`, `contact`, `demand_signal`.

### `job_analysis`
`id`, `job_id`, `analysis_version`, `provider`, `model`, `prompt_version`, `schema_version`, `input_hash`, `result_json`, `confidence`, `status`, `created_at`.

### `job_scores`
`id`, `job_id`, `score_version`, `total_score`, `skill_fit_score`, `scope_score`, `demand_score`, `budget_score`, `contact_score`, `delivery_fit_score`, `disposition`, `reason_json`, `created_at`.

### `capabilities`
`id`, `service_group`, `capability_name`, `level`, `evidence_description`, `limitations`, `active`, `version`.

### `contacts`
`id`, `job_id`, `email_address`, `contact_name`, `contact_role`, `contact_status`, `evidence_url`, `evidence_text`, `verified_at`, `verification_method`, `created_at`.

Contact statuses: `GMAIL_READY`, `PLATFORM_ONLY`, `REJECTED`.

### `outreach_messages`
`id`, `job_id`, `contact_id`, `provider`, `language`, `subject`, `body_text`, `draft_status`, `sending_mode_at_creation`, `approval_status`, `approved_by`, `approved_at`, `sent_at`, `provider_message_id`, `provider_thread_id`, `reply_status`, `follow_up_count`, `last_error`.

Draft states: `DRAFT`, `PENDING_APPROVAL`, `APPROVED`, `SENT`, `FAILED`, `CANCELLED`. Reply states: `NONE`, `REPLIED`, `POSITIVE`, `NEGATIVE`, `OPT_OUT`.

### `suppression_entries`
`id`, `email_normalized`, `domain`, `reason`, `source`, `created_at`, `active`. Check before every send.

### `audit_events`
`id`, `actor_type`, `actor_id`, `action`, `entity_type`, `entity_id`, `before_json`, `after_json`, `reason`, `created_at`, `correlation_id`.

### `system_settings`
Versioned key/value settings for modes, quotas, rate limits, feature flags and global pause switches. Never store plaintext credentials here.

## 3. Relationships

```mermaid
erDiagram
    SOURCES ||--o{ SOURCE_RUNS : executes
    SOURCES ||--o{ RAW_RECORDS : captures
    SOURCE_RUNS ||--o{ RAW_RECORDS : produces
    JOBS ||--o{ JOB_EVIDENCE : supported_by
    RAW_RECORDS ||--o{ JOB_EVIDENCE : cited_by
    JOBS ||--o{ JOB_ANALYSIS : analyzed_as
    JOBS ||--o{ JOB_SCORES : scored_as
    JOBS ||--o{ CONTACTS : has
    JOBS ||--o{ OUTREACH_MESSAGES : receives
    CONTACTS ||--o{ OUTREACH_MESSAGES : addressed_by
```

## 4. Indexes and constraints

- Unique `(source_id, external_id)` where external_id is not null.
- Unique or partial unique index on `dedupe_fingerprint` where appropriate.
- Index `jobs(lifecycle_status, created_at)`.
- Index `jobs(country_code, engagement_type, remote_status)`.
- Index `sources(enabled, next_scan_at, policy_status)`.
- Index `outreach_messages(draft_status, sent_at)`.
- Unique normalized email constraint for active suppression entries.
- Add foreign keys and check constraints for score ranges and confidence 0..1.

## 5. Data retention

**OPEN:** define retention durations by source and jurisdiction. Do not assume that publicly visible data can be retained indefinitely. Provide deletion/anonymization workflows and retain only what is necessary for the documented purpose.
