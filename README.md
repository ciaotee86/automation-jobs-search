# IT Freelance Job Hunter

24/7 autonomous freelance job discovery, deterministic eligibility filtering, Gemini AI qualification, and evidence-backed Gmail outreach console with fail-closed safety gates.

## Safety Posture (Default Fail-Closed)

This repository ships with **Shadow Mode** enforced by default:

- `OUTREACH_MODE=shadow`
- `GMAIL_MCP_ALLOW_SEND=false`
- `OUTREACH_GLOBAL_PAUSE=true`

Key invariants:
- No external email can be dispatched while `OUTREACH_MODE=shadow`, `GMAIL_MCP_ALLOW_SEND=false`, or `OUTREACH_GLOBAL_PAUSE=true`.
- Only sources with `policy_status=APPROVED` and `enabled=true` can run; automated Upwork scraping is permanently blocked.
- All adapter HTTP fetches pass through an SSRF guard; no guessed email addresses are permitted without `job_evidence` spans.

## Architecture

- **Backend & Workers (`backend/`)**: Python 3.12+ modular monolith using FastAPI, SQLAlchemy 2 (async), Alembic, PostgreSQL 16, Redis 7, `arq`, `google-genai`, and `google-api-python-client`.
- **Dashboard (`apps/dashboard/`)**: Next.js 15 (App Router, TypeScript, Tailwind CSS) in `Operate` mode (`Concept A: Signal Desk`).
- **Infrastructure (`infra/`, `docker-compose.yml`)**: Docker Compose deployment target for Solare KVM VPS (8 GB RAM / 25 GB storage) with `cloudflared` / Caddy ingress, log rotation, and encrypted PostgreSQL backup/restore scripts.

## Repository Layout

```text
.
├── backend/              # FastAPI API, arq workers, DB models, domain modules
├── apps/dashboard/       # Next.js 15 operator web dashboard
├── infra/                # Caddyfile, backup/restore & retention scripts
├── specs/                # Feature specifications, plan.md, tasks.md, ADRs
├── Documents/            # Source requirements & architecture reference docs
├── pyproject.toml        # Python >=3.12 backend & dev dependencies
├── .env.example          # Environment variable template (no real secrets)
├── .gitignore
└── .dockerignore
```

## Quickstart (Local Development)

1. **Create environment file**
   ```powershell
   Copy-Item .env.example .env
   # Populate local secrets in .env (keep OUTREACH_MODE=shadow)
   ```

2. **Backend Python environment (`>=3.12`)**
   Using `uv`:
   ```powershell
   uv venv
   .\.venv\Scripts\Activate.ps1
   uv pip install -e ".[dev]"
   ```
   Or using standard `venv`:
   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install --upgrade pip
   python -m pip install -e ".[dev]"
   ```

3. **Quality & test commands**
   ```powershell
   pytest
   ruff check backend
   mypy backend
   ```

## Specifications & ADRs

- [Feature Specification](specs/001-it-freelance-job-hunter/spec.md)
- [Implementation Plan](specs/001-it-freelance-job-hunter/plan.md)
- [Tasks Breakdown](specs/001-it-freelance-job-hunter/tasks.md)
- [Architecture Decision Records (ADR-001 to ADR-007)](specs/001-it-freelance-job-hunter/adrs/ADR-001-to-007.md)
