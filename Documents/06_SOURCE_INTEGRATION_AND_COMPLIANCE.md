# 06 — Source Integration & Compliance

## 1. Source onboarding is a gate, not a coding shortcut

No source adapter may run automatically until its source record is `APPROVED`.

For each source, record:
- exact domain/product and intended data categories;
- official API, RSS, public page or manual method;
- terms of service and automation clauses;
- robots/access guidance where relevant;
- authentication requirements;
- rate limits and attribution requirements;
- restrictions on storage, reuse and redistribution;
- whether contact extraction is permitted;
- evidence URL, reviewer and review date;
- re-review date or trigger.

A public page is not automatically permission for automated collection or commercial reuse.

## 2. Source categories to research

Candidates only; none is automatically approved:
- freelance marketplaces other than excluded Upwork;
- job boards and remote-work boards;
- public RFP/RFQ portals;
- public communities and social posts;
- company websites and careers pages;
- search engine discovery where permitted.

Potential names previously discussed include Contra, PeoplePerHour, Freelancer, Reddit and job boards. Their inclusion requires individual policy review.

## 3. Explicit exclusions and safeguards

- Upwork: excluded from automated scraping.
- Do not bypass login, CAPTCHA, paywalls, technical restrictions or platform messaging.
- Do not use leaked/private datasets.
- Do not rotate identities, proxies or accounts to evade limits.
- Do not infer email addresses from common patterns.
- Do not collect unnecessary sensitive personal data.
- Do not treat a source's terms as interchangeable with another source's terms.

## 4. Adapter contract

Each adapter should implement:
- `validate_config()`
- `health_check()`
- `fetch_page(cursor, since, limit)`
- `normalize(raw_item)`
- `get_rate_limit_state()`
- `close()`

Adapter output DTO:
```json
{
  "source_key": "source-native-id-or-stable-key",
  "source_url": "https://example.com/listing/123",
  "retrieved_at": "2026-12-13T00:00:00Z",
  "title": "Example project",
  "description": "Source-provided text",
  "location_text": "Canada",
  "published_at": null,
  "metadata": {},
  "raw_payload": {}
}
```

Never make the adapter decide qualification or outreach eligibility.

## 5. Source approval states

- `PENDING_REVIEW`: disabled.
- `APPROVED`: may run within approved access method and rate limits.
- `BLOCKED`: disabled; policy or access prohibits use.
- `REVIEW_DUE`: pause until re-reviewed if configured as fail-closed.

## 6. Source quality evaluation

Track by source and time window:
- unique records discovered;
- duplicate rate;
- hard-filter rejection rate;
- qualified rate;
- open/closed/unknown status distribution;
- Gmail-ready rate;
- worker/API error rate;
- time and token cost per qualified record.

A source should be paused or deprioritized if it persistently produces noise, inaccessible content or unacceptable risk.

## 7. Legal review

Before production outreach, verify applicable commercial-email and privacy requirements for the sender and recipient jurisdictions. Requirements may differ across the US, Canada, Australia, EU/UK and Vietnam. Obtain current official guidance or qualified legal advice where necessary. This document does not assert a complete legal analysis.

Store opt-outs and suppression entries centrally. A stop request must prevent all future outreach to the relevant address/domain according to the approved policy.
