# 14 — Decisions, Proposals & Open Questions

## 1. Confirmed by the user

| Topic | Confirmed decision |
|---|---|
| Product scope | Job Hunter for freelance IT opportunities; both Active and Potential Demand |
| Demand priority | Active Demand first |
| Markets | US, Canada, Australia, Europe, Vietnam |
| Exclusions | India and Middle East; Japan excluded |
| Languages | English and Vietnamese |
| Engagement | Freelance/contract/project/part-time short-term |
| Work mode | Fully remote from Vietnam; no onsite/travel |
| Duration | Micro-project 1–5 days; short-term 1–8 weeks |
| Budget | Do not reject solely because budget is undisclosed |
| Contact | Gmail only; no guessed email; platform-only stays platform-only |
| Upwork | Excluded from automated scraping |
| Email mode | Hybrid: Shadow → Approval → Controlled Auto |
| Dashboard | Separate web dashboard |
| Runtime | VPS backend/workers 24/7, independent of user's PC |
| AI processing | Dynamic batch; max 30 jobs/request; structured JSON keyed by job_id; selective retries |
| Source strategy | Signal-based discovery; expand only sources with proven quality |
| Monitoring | Adaptive based on quality, not raw post volume |
| Existing code approach | Inspect/reuse existing project before redesign |

## 2. Proposed, not finalized

- Modular monolith backend with separate workers.
- Python + FastAPI.
- PostgreSQL.
- Redis queue.
- React/Next.js dashboard.
- Docker Compose VPS deployment.
- 100-point scoring model and proposed thresholds.
- Specific queue framework, reverse proxy, auth implementation and repository structure.
- Exact scan intervals, quota values, email rate limits and follow-up schedule.

## 3. Open decisions required before implementation

### Product and capability
1. Final service catalog: which services will actually be offered?
2. Final capability level and evidence for each service.
3. What portfolio/project evidence may be shown in outreach?
4. What is the approved sender display name, signature and business identity?

### Sources and compliance
5. Which exact sources are approved after terms/API/RSS review?
6. What data may be stored and for how long per source?
7. Which recipient jurisdictions are included in the first pilot?
8. What legal/compliance review is required before commercial outreach?

### Technical
9. Is this a new repository or an extension of an existing Opportunity Hunter codebase?
10. Confirm backend/frontend stack.
11. Choose queue framework.
12. Choose authentication method and deployment domain.
13. Choose Gemini model after verifying current model ID, quotas and limits.
14. Confirm whether Gmail integration uses direct Gmail API or an existing local MCP bridge; production VPS must not depend on a personal desktop process.

### Scoring and operations
15. Approve score weights, thresholds and hard filters.
16. Set discovery and deep-analysis quotas.
17. Set source-specific adaptive scheduling thresholds.
18. Define retention and deletion policy.
19. Define initial pilot size and success criteria.

### Email
20. Define conservative daily/domain limits and cooldowns.
21. Define maximum follow-up count and delay.
22. Define exact low-risk criteria eligible for Controlled Auto.
23. Decide how ambiguous replies are handled.

## 4. Blocking dependencies

Do not enable:
- automated source collection until source approval;
- real Gmail sending until sender identity, compliance policy and explicit approval exist;
- Controlled Auto until the Shadow and Approval phases have passed their release gates;
- scoring-based rejection until capability matrix and scoring rules are approved.

## 5. Architecture Decision Records to create

- ADR-001: Modular monolith vs microservices.
- ADR-002: Backend and dashboard technology.
- ADR-003: Queue framework and retry semantics.
- ADR-004: Source adapter access policy.
- ADR-005: AI model/provider and schema versioning.
- ADR-006: Gmail authorization and send gate.
- ADR-007: VPS deployment, backup and observability.
