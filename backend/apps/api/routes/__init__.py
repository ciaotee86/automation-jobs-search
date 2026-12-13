"""API v1 route modules."""

from backend.apps.api.routes import (
    audit,
    auth,
    capabilities,
    dashboard,
    dlq,
    health,
    jobs,
    outreach,
    priority_queue,
    settings,
    sources,
    suppressions,
)

__all__ = [
    "audit",
    "auth",
    "capabilities",
    "dashboard",
    "dlq",
    "health",
    "jobs",
    "outreach",
    "priority_queue",
    "settings",
    "sources",
    "suppressions",
]
