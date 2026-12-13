"""Idempotent seed script for initial Capability Matrix and safe SystemSettings."""

from __future__ import annotations

import asyncio
import os
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import Capability, CapabilityLevel, SystemSetting
from backend.db.session import dispose_engine, get_session_factory, init_engine

DEFAULT_CAPABILITIES: tuple[dict[str, Any], ...] = (
    {
        "service_group": "Business Automation & API Integration",
        "capability_name": "Workflow Automation, Webhooks & Third-Party API Integration",
        "level": CapabilityLevel.L1_PROVEN,
        "evidence_description": (
            "Proven delivery of REST/webhook integrations, Zapier/Make/n8n workflows, "
            "Python automation scripts, and CRM/SaaS data synchronization."
        ),
        "limitations": "Excludes legacy proprietary enterprise ESBs requiring on-premise VPN.",
        "active": True,
        "version": "v1",
    },
    {
        "service_group": "Website Development & Maintenance",
        "capability_name": "Responsive Web Apps, Landing Pages & Full-Stack Maintenance",
        "level": CapabilityLevel.L1_PROVEN,
        "evidence_description": (
            "Proven delivery of Next.js, React, TypeScript, Tailwind CSS, FastAPI/Python "
            "web applications, bug fixes, performance optimization, and ongoing maintenance."
        ),
        "limitations": "Micro-projects (1-5 days) and short-term engagements (1-8 weeks) only.",
        "active": True,
        "version": "v1",
    },
    {
        "service_group": "AI Application Integration",
        "capability_name": "LLM API Integration, Structured Extraction & RAG Workflows",
        "level": CapabilityLevel.L2_AI_ASSISTED,
        "evidence_description": (
            "AI-assisted delivery supervised end-to-end by operator: Gemini/OpenAI API "
            "integration, schema-validated JSON extraction, prompt guards, and chatbots."
        ),
        "limitations": (
            "Requires human-in-the-loop review; excludes autonomous high-impact "
            "decisions without human approval."
        ),
        "active": True,
        "version": "v1",
    },
    {
        "service_group": "UI/UX Design",
        "capability_name": "Web App Interface Design, Wireframes & Design-to-Code",
        "level": CapabilityLevel.L2_AI_ASSISTED,
        "evidence_description": (
            "AI-assisted UI/UX prototyping, dashboard layouts, Figma-to-React/Tailwind "
            "implementation, and accessibility/responsive refinement."
        ),
        "limitations": "Excludes bespoke 3D/WebGL brand campaigns or native print branding.",
        "active": True,
        "version": "v1",
    },
    {
        "service_group": "Restricted & Experimental Data/Backend",
        "capability_name": "Large-Scale Data Processing & Complex Database Engineering",
        "level": CapabilityLevel.L3_EXPERIMENTAL,
        "evidence_description": (
            "Experimental capacity for bounded ETL pipelines and complex PostgreSQL tuning "
            "when scope is small and clearly verifiable."
        ),
        "limitations": (
            "Requires manual scope review; reject high-volume streaming or multi-terabyte "
            "production migrations."
        ),
        "active": True,
        "version": "v1",
    },
    {
        "service_group": "Out-of-Scope Systems",
        "capability_name": (
            "Large SaaS, Complex Mobile, Custom Payments, DevOps, Security & Strict-SLA Systems"
        ),
        "level": CapabilityLevel.L4_OUT_OF_SCOPE,
        "evidence_description": (
            "Explicitly out-of-scope: large multi-tenant SaaS, complex native mobile apps, "
            "custom payment/checkout flows, complex cloud/DevOps, security-critical or "
            "sensitive-data systems, autonomous high-impact AI, and strict 24/7 SLA contracts."
        ),
        "limitations": "Never auto-qualify; hard-penalize or reject in scoring.",
        "active": True,
        "version": "v1",
    },
)

DEFAULT_SYSTEM_SETTINGS: tuple[dict[str, Any], ...] = (
    {
        "key": "outreach_mode",
        "value_json": {"value": "shadow"},
        "description": "Global outreach sending mode: shadow | approval | controlled_auto.",
    },
    {
        "key": "gmail_allow_send",
        "value_json": {"value": False},
        "description": "Fail-closed flag authorizing Gmail API send execution.",
    },
    {
        "key": "outreach_global_pause",
        "value_json": {"value": True},
        "description": "Master kill switch pausing all outreach send operations.",
    },
    {
        "key": "discovery_paused",
        "value_json": {"value": False},
        "description": "Pause switch halting scheduled source discovery runs.",
    },
    {
        "key": "ai_processing_paused",
        "value_json": {"value": False},
        "description": "Pause switch halting batched Gemini analysis workers.",
    },
    {
        "key": "deep_analysis_daily_quota",
        "value_json": {"value": 20},
        "description": "Maximum number of deep-analysis runs allocated per UTC day.",
    },
    {
        "key": "daily_send_cap",
        "value_json": {"value": 5},
        "description": "Conservative maximum outreach emails permitted per UTC day.",
    },
    {
        "key": "per_domain_daily_cap",
        "value_json": {"value": 2},
        "description": "Maximum outreach emails permitted per recipient domain per UTC day.",
    },
    {
        "key": "max_follow_ups",
        "value_json": {"value": 1},
        "description": "Maximum follow-up messages permitted per thread when no reply arrives.",
    },
    {
        "key": "follow_up_delay_hours",
        "value_json": {"value": 72},
        "description": "Minimum waiting period in hours before scheduling a follow-up.",
    },
    {
        "key": "raw_retention_days",
        "value_json": {"value": 30},
        "description": "Default retention duration in days for raw_records payloads.",
    },
)


async def seed_defaults(session: AsyncSession) -> dict[str, int]:
    """Idempotently insert default capabilities and safe system_settings."""
    capabilities_created = 0
    settings_created = 0

    for item in DEFAULT_CAPABILITIES:
        stmt = select(Capability).where(
            Capability.service_group == item["service_group"],
            Capability.capability_name == item["capability_name"],
            Capability.version == item["version"],
        )
        existing = await session.scalar(stmt)
        if existing is None:
            session.add(Capability(**item))
            capabilities_created += 1

    for setting in DEFAULT_SYSTEM_SETTINGS:
        stmt = select(SystemSetting).where(SystemSetting.key == setting["key"])
        existing_setting = await session.scalar(stmt)
        if existing_setting is None:
            session.add(
                SystemSetting(
                    key=setting["key"],
                    value_json=setting["value_json"],
                    version=1,
                    description=setting["description"],
                    updated_by="system_seed",
                )
            )
            settings_created += 1

    await session.commit()
    return {
        "capabilities_created": capabilities_created,
        "settings_created": settings_created,
    }


async def _run_cli() -> None:
    database_url = os.getenv(
        "DATABASE_URL",
        "postgresql+asyncpg://postgres:postgres@localhost:5432/jobhunter",
    )
    init_engine(database_url)
    try:
        factory = get_session_factory()
        async with factory() as session:
            counts = await seed_defaults(session)
            print(f"Seed complete: {counts}")
    finally:
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(_run_cli())
