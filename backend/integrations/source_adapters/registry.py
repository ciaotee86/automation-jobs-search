"""Factory for resolving a permitted Source ORM record to its SourceAdapter."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from backend.core.errors import PolicyViolationError, ValidationFailedError
from backend.db.models.enums import AccessMethod, PolicyStatus
from backend.integrations.source_adapters.authorized_alert import AuthorizedAlertAdapter
from backend.integrations.source_adapters.base import SourceAdapter
from backend.integrations.source_adapters.freelancermap import FreelancermapAdapter
from backend.integrations.source_adapters.mock_fixture import MockFixtureAdapter
from backend.integrations.source_adapters.peopleperhour import PeoplePerHourAdapter
from backend.integrations.source_adapters.remoteok import RemoteOKAdapter
from backend.integrations.source_adapters.remotive import RemotiveAdapter

if TYPE_CHECKING:
    from backend.db.models import Source

_ADAPTER_FACTORIES: dict[str, type[SourceAdapter]] = {
    "authorized_alert": AuthorizedAlertAdapter,
    "freelancermap": FreelancermapAdapter,
    "mock_fixture": MockFixtureAdapter,
    "peopleperhour": PeoplePerHourAdapter,
    "remoteok": RemoteOKAdapter,
    "remotive": RemotiveAdapter,
}


def register_adapter(name: str, adapter_cls: type[SourceAdapter]) -> None:
    """Register a SourceAdapter implementation by config key."""
    _ADAPTER_FACTORIES[name.strip().lower()] = adapter_cls


def build_adapter_for_source(source: Source) -> SourceAdapter:
    """Instantiate the configured SourceAdapter after verifying APPROVED policy gate."""
    if source.policy_status != PolicyStatus.APPROVED or not source.enabled:
        raise PolicyViolationError(
            "Cannot instantiate adapter for unapproved or disabled source.",
            details={
                "source_id": str(source.id),
                "policy_status": source.policy_status.value,
                "enabled": bool(source.enabled),
            },
        )

    cfg: dict[str, Any] = dict(source.config_json or {})
    adapter_name = str(cfg.get("adapter") or "").strip().lower()

    if adapter_name in _ADAPTER_FACTORIES:
        cls = _ADAPTER_FACTORIES[adapter_name]
        return cls(source_id=source.id, base_url=source.base_url, config=cfg)

    if not adapter_name and source.base_url:
        host = (urlsplit(source.base_url).hostname or "").strip().lower()
        if host == "remoteok.com" or host.endswith(".remoteok.com") or host == "remoteok.io" or host.endswith(".remoteok.io"):
            return RemoteOKAdapter(source_id=source.id, base_url=source.base_url, config=cfg)
        if host == "remotive.com" or host.endswith(".remotive.com") or host == "remotive.io" or host.endswith(".remotive.io"):
            return RemotiveAdapter(source_id=source.id, base_url=source.base_url, config=cfg)
        if source.access_method in {AccessMethod.PUBLIC_WEB_APPROVED, AccessMethod.PUBLIC_WEB}:
            if host == "peopleperhour.com" or host.endswith(".peopleperhour.com"):
                return PeoplePerHourAdapter(source_id=source.id, base_url=source.base_url, config=cfg)
            if host == "freelancermap.com" or host.endswith(".freelancermap.com"):
                return FreelancermapAdapter(source_id=source.id, base_url=source.base_url, config=cfg)

    if source.access_method == AccessMethod.AUTHORIZED_ALERT:
        return AuthorizedAlertAdapter(source_id=source.id, base_url=source.base_url, config=cfg)

    if source.access_method == AccessMethod.MANUAL_IMPORT or "fixtures" in cfg or "items" in cfg:
        return MockFixtureAdapter(source_id=source.id, base_url=source.base_url, config=cfg)

    raise ValidationFailedError(
        f"No adapter configured for access_method='{source.access_method.value}'.",
        details={"source_id": str(source.id), "adapter": adapter_name or None},
    )
