"""Source adapter contracts, SSRF validation, and fixture/live adapters."""

from backend.integrations.source_adapters.base import (
    AdapterItemDTO,
    FetchPageError,
    FetchPageResult,
    RateLimitState,
    SourceAdapter,
    SourceHealthCheckResult,
)
from backend.integrations.source_adapters.mock_fixture import MockFixtureAdapter
from backend.integrations.source_adapters.registry import (
    build_adapter_for_source,
    register_adapter,
)
from backend.integrations.source_adapters.ssrf import (
    SSRFBlockedError,
    is_disallowed_ip,
    validate_outbound_url,
)

__all__ = [
    "AdapterItemDTO",
    "FetchPageError",
    "FetchPageResult",
    "MockFixtureAdapter",
    "RateLimitState",
    "SSRFBlockedError",
    "SourceAdapter",
    "SourceHealthCheckResult",
    "build_adapter_for_source",
    "is_disallowed_ip",
    "register_adapter",
    "validate_outbound_url",
]
