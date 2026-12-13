# 01 — Product Requirements

## 1. Product statement

Build a continuously running service that discovers relevant short-term IT freelance opportunities, assesses them against the user's actual capabilities, identifies permitted Gmail contact routes, prepares personalized outreach, and presents the complete pipeline in a web dashboard.

The system runs on a VPS independently of the user's personal computer. The user accesses it through a browser dashboard.

## 2. Business outcomes

- Find real, actionable freelance opportunities rather than maximize raw listing volume.
- Prefer explicitly advertised demand; also detect evidence-backed potential demand.
- Avoid unsuitable employment arrangements and opportunities that cannot be performed remotely from Vietnam.
- Reduce repetitive research and proposal drafting while retaining human control over consequential commitments.
- Measure conversion from discovery through reply and project won.

## 3. Confirmed scope and constraints

| Area | Requirement |
|---|---|
| Demand types | Active Demand and Potential Demand; Active Demand has priority |
| Markets | US, Canada, Australia, Europe and Vietnam |
| Exclusions | India and Middle East; Japan not included |
| Languages | English and Vietnamese |
| Work type | Freelance/contract/project/part-time short-term; not full-time employment |
| Delivery mode | Fully remote from Vietnam; no onsite or travel |
| Duration | Micro-project 1–5 days; short-term 1–8 weeks |
| Budget | Unknown budget is not an automatic rejection; record `budget_unknown` |
| Contact | Gmail is the only outreach channel |
| Contact without email | Preserve as `Platform Only`; do not bypass platform messaging |
| Email workflow | Hybrid: Shadow → Approval → Controlled Auto |
| Dashboard | Separate web dashboard |
| Runtime | VPS backend/workers continuously running; client browser independent |
| Sources | Expand carefully; only permitted access methods |
| Upwork | Excluded from automated scraping |
| Processing | Hybrid dynamic batching; max 30 jobs/request, lower for long records |
| AI result | Structured output keyed by `job_id`; persist raw data before AI call |

## 4. Demand definitions

### Active Demand
A public, explicit request for a freelancer/developer/automation specialist, project proposal, quote, RFP/RFQ or equivalent.

### Potential Demand
A specific public signal of a business problem that plausibly maps to a service in the service catalog, even when no explicit hiring post exists.

Potential Demand must include evidence and a reasoned problem hypothesis. A generic company profile or weak assumption is insufficient.

## 5. Work eligibility rules

A candidate is ineligible if it requires:
- full-time employment rather than freelance/contract work;
- onsite attendance, relocation or travel;
- work that cannot reasonably be delivered remotely from Vietnam;
- a prohibited geography under the configured country policy;
- a source or contact method that requires prohibited access or circumvention.

Do not infer a client's location from nationality, name or language. Use explicit company/job location evidence.

## 6. Service and capability matching

The system must use a versioned capability matrix. It must distinguish:
- proven work and evidence;
- AI-assisted capability the user can understand, test and supervise;
- experimental capability;
- out-of-scope work.

Proposed levels:
- `L1_PROVEN`
- `L2_AI_ASSISTED`
- `L3_EXPERIMENTAL`
- `L4_OUT_OF_SCOPE`

The system must not treat “an AI coding agent can generate code” as proof that the user can safely deliver and maintain the result.

Initial service groups to validate:
1. Business Automation & API Integration.
2. Website Development & Maintenance.
3. AI Application Integration.
4. UI/UX Design.
5. Restricted/experimental work: large-scale data processing, complex backend/database.
6. Not accepted: large SaaS, complex mobile apps, custom payment/checkout, complex cloud/DevOps, security-critical systems, sensitive-data systems, autonomous high-impact AI without human approval, strict SLA work.

The catalog and individual capability levels remain editable configuration, not hard-coded assumptions.

## 7. Prioritization

A 100-point score is **PROPOSED**, not finalized:

| Criterion | Proposed weight |
|---|---:|
| Skill fit | 30 |
| Scope clarity | 20 |
| Real demand evidence | 15 |
| Budget/payment transparency | 15 |
| Valid Gmail contact | 10 |
| Deadline/complexity fit | 10 |
| Total | 100 |

Proposed bands: 80–100 Priority; 60–79 Review; below 60 Reject. Hard eligibility rules override score.

Unknown budget must be neutral/unknown, not fabricated or automatically rejected. The scoring implementation must expose component scores and evidence.

## 8. Success metrics

Track at minimum:
- jobs discovered;
- unique jobs after deduplication;
- qualified jobs;
- Priority / Review / Reject;
- Gmail Ready / Platform Only / Rejected;
- drafts created;
- emails sent;
- replies;
- positive replies;
- projects won;
- source-level discovery and qualification rates;
- processing cost and failure rates.

Never count a draft as a sent email.

## 9. Out of scope for initial release

- Automated applications or bidding inside freelance platforms.
- Scraping Upwork.
- Circumventing login, CAPTCHA, paywalls, rate limits or platform messaging restrictions.
- Sending email from guessed or unverified addresses.
- Fully autonomous negotiation, pricing commitments or milestone promises.
- Building a CRM replacement or general-purpose job marketplace.
