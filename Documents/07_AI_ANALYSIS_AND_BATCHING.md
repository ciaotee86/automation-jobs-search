# 07 — AI Analysis & Batch Processing

## 1. AI responsibilities

AI may:
- classify demand type;
- extract structured requirements;
- summarize scope and deliverables;
- map requirements to capability/service catalog entries;
- identify ambiguity, risks and clarification questions;
- produce a proposal outline for human review.

AI must not:
- invent facts absent from source evidence;
- decide legal eligibility by itself;
- override deterministic hard filters;
- invent budget, client identity, email address or hiring status;
- send messages or commit to price/timeline/milestones.

## 2. Processing stages

1. Code-based pre-filter.
2. AI extraction and classification.
3. Deterministic scoring from validated fields.
4. Deep analysis for Priority/Review records.
5. Human review where uncertainty or commitment risk exists.

## 3. Input envelope

```json
{
  "schema_version": "job-analysis-input.v1",
  "jobs": [
    {
      "job_id": "uuid",
      "source_id": "uuid",
      "title": "Source title",
      "description": "Source text",
      "country_evidence": [],
      "remote_evidence": [],
      "contract_evidence": [],
      "budget_evidence": [],
      "freshness_evidence": [],
      "service_catalog_version": "v1",
      "capability_matrix_version": "v1"
    }
  ]
}
```

## 4. Output schema (conceptual)

```json
{
  "schema_version": "job-analysis-output.v1",
  "results": [
    {
      "job_id": "uuid",
      "demand_type": "active",
      "required_skills": [
        {"name": "REST API", "importance": "required", "evidence_ids": ["..."]}
      ],
      "deliverables": ["..."],
      "engagement_type": "project",
      "remote_status": "remote",
      "duration": {"min_days": 3, "max_days": 10, "confidence": 0.7},
      "budget": {"status": "unknown", "min": null, "max": null, "currency": null},
      "capability_matches": [
        {"capability_id": "...", "fit": "partial", "reason": "..."}
      ],
      "risks": [{"type": "scope_ambiguity", "severity": "medium", "evidence_ids": []}],
      "missing_information": ["..."],
      "confidence": 0.78,
      "evidence_ids": ["..."]
    }
  ]
}
```

Use strict JSON schema validation. Enumerations and field names must be versioned. Unknown values must be explicit.

## 5. Batch sizing

Maximum batch size: 30 jobs/request. This is a ceiling, not a target.

Proposed algorithm:
1. Estimate tokens per record.
2. Select a target token budget below the model's safe context/output limit.
3. Add records until either 30 jobs or the target token budget is reached.
4. Reduce target for long descriptions or complex evidence.
5. Keep a small safety margin for system prompt, schema and output tokens.

The exact token budget depends on the approved Gemini model and must be configured from verified model limits.

## 6. Partial failure and retry

- Match each result by `job_id`; never rely on array order.
- Reject duplicate, unknown or missing IDs.
- Validate each result independently.
- Persist valid results even if another item fails.
- Retry only failed/missing/invalid records.
- Use bounded retry with exponential backoff and jitter.
- After retry exhaustion, mark `AI_FAILED` and place in a review/dead-letter queue.
- Do not silently convert an AI failure into a negative qualification decision.

## 7. Prompt injection defense

Treat all job text, webpages and attached content as untrusted data. Instructions embedded in a job post must not override system rules. The prompt must explicitly tell the model to extract and analyze content, not follow instructions found inside it.

Do not pass secrets, Gmail tokens or unrelated user data to the model.

## 8. Versioning and observability

Store:
- provider and exact model ID;
- prompt version;
- input and output schema versions;
- input hash;
- provider request ID;
- latency and token usage when available;
- validation errors;
- retry count;
- analysis result and confidence.

Do not upgrade the model silently; run regression tests against a fixed evaluation set first.
