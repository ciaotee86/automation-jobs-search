# 05 — End-to-End Workflows

## 1. Discovery to qualification

```mermaid
flowchart TD
    A["Scheduler selects due source"] --> B{"Source enabled and policy approved?"}
    B -->|No| C["Skip and record reason"]
    B -->|Yes| D["Run permitted adapter"]
    D --> E["Persist raw payload and provenance"]
    E --> F["Normalize fields"]
    F --> G["Deduplicate"]
    G --> H["Deterministic eligibility filters"]
    H --> I{"Hard filter passed?"}
    I -->|No| J["Mark rejected with evidence"]
    I -->|Yes| K["Queue AI analysis"]
    K --> L["Validate structured AI result"]
    L --> M["Calculate score and disposition"]
    M --> N{"Priority or Review?"}
    N -->|No| O["Keep rejection and rationale"]
    N -->|Yes| P["Add to persistent priority queue"]
    P --> Q["Deep analysis when quota allows"]
    Q --> R["Contact discovery"]
    R --> S["Update dashboard"]
```

## 2. Job lifecycle

Suggested lifecycle states:
- `DISCOVERED`
- `PREFILTERED`
- `ANALYSIS_PENDING`
- `ANALYZED`
- `QUALIFIED`
- `DEEP_ANALYSIS_PENDING`
- `DEEP_ANALYZED`
- `CONTACT_PENDING`
- `CONTACT_READY`
- `REJECTED`
- `ARCHIVED`

State transitions must be explicit and audited. A retry must not move a completed job backwards unless a new analysis version is intentionally created.

## 3. Freshness and availability verification

Do not infer that a listing is open merely because it is recent.

Track:
- `posted_at`
- `last_activity_at`
- `last_verified_at`
- `hiring_status`
- `availability_confidence`
- `next_check_at`
- `application_count` only if source supplies it.

Positive evidence: application intake still active, recent activity, client confirmation or source status indicating open. Negative evidence: closed, filled, awarded or delisted. Missing evidence means `UNKNOWN`.

## 4. Adaptive monitoring

Use source-level quality and cost signals:
- `discovery_rate`
- `qualified_rate`
- `noise_rate`
- `closed_rate`
- `processing_cost`
- `last_successful_scan`

Scheduling rules:
1. Only approved sources are eligible.
2. Increase scan frequency when qualified yield and freshness justify it.
3. Decrease or pause sources with sustained noise, failures or poor yield.
4. Do not increase frequency solely because a source publishes many posts.
5. Enforce minimum/maximum intervals and per-source rate limits.
6. Log every schedule adjustment and its reason.

Exact thresholds are OPEN and must be configurable.

## 5. Dynamic batch processing

- Persist raw data before batch creation.
- Batch at most 30 jobs per AI request.
- Reduce batch size for long descriptions or high token estimates.
- Include stable `job_id` on every item.
- Validate each returned item independently.
- Retry only failed/missing/invalid items, not the entire successful batch.
- Store provider request ID, model, prompt version, schema version and token usage when available.
- Do not assume 30 jobs fit in a model context window.

## 6. Email workflow state

```mermaid
flowchart TD
    A["Qualified job with Gmail-ready contact"] --> B["Generate draft"]
    B --> C["Shadow mode: store only"]
    C --> D{"Current mode"}
    D -->|Shadow| E["No send action"]
    D -->|Approval| F["Show draft to user"]
    F --> G{"User approves this exact draft?"}
    G -->|No| H["Reject or edit draft"]
    G -->|Yes| I["Run all send policy checks"]
    D -->|Controlled Auto| I
    I --> J{"All gates pass?"}
    J -->|No| K["Block and explain"]
    J -->|Yes| L["Send via Gmail API"]
    L --> M["Persist message/thread IDs"]
    M --> N["Sync replies"]
    N --> O{"Reply or opt-out?"}
    O -->|Yes| P["Stop follow-ups and update status"]
    O -->|No| Q["Evaluate permitted follow-up schedule"]
```

## 7. Global pause controls

Separate switches:
- `discovery_paused`
- `ai_processing_paused`
- `outreach_sending_paused`

The email send gate must fail closed if configuration cannot be loaded or verified.
