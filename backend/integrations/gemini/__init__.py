"""Gemini AI provider adapter and prompt-injection isolation utilities."""

from backend.integrations.gemini.client import (
    GeminiClient,
    GeminiProviderError,
    GeminiRequest,
    GeminiResponse,
    GoogleGenAIClient,
    MockGeminiClient,
    TokenUsage,
    classify_gemini_exception,
    parse_json_payload,
)
from backend.integrations.gemini.pool import (
    GeminiQuotaTracker,
    QuotaRotatingGeminiClient,
    build_gemini_client,
    mask_api_key,
)
from backend.integrations.gemini.prompt_guard import (
    UNTRUSTED_DATA_CLOSE_TAG,
    UNTRUSTED_DATA_OPEN_TAG,
    UNTRUSTED_DATA_SYSTEM_RULE,
    assert_no_secrets_in_payload,
    build_isolated_system_instruction,
    redact_provider_error,
    sanitize_untrusted_structure,
    sanitize_untrusted_text,
    wrap_untrusted_block,
    wrap_untrusted_json_payload,
)

__all__ = [
    "GeminiClient",
    "GeminiProviderError",
    "GeminiQuotaTracker",
    "GeminiRequest",
    "GeminiResponse",
    "GoogleGenAIClient",
    "MockGeminiClient",
    "QuotaRotatingGeminiClient",
    "TokenUsage",
    "UNTRUSTED_DATA_CLOSE_TAG",
    "UNTRUSTED_DATA_OPEN_TAG",
    "UNTRUSTED_DATA_SYSTEM_RULE",
    "assert_no_secrets_in_payload",
    "build_gemini_client",
    "build_isolated_system_instruction",
    "classify_gemini_exception",
    "mask_api_key",
    "parse_json_payload",
    "redact_provider_error",
    "sanitize_untrusted_structure",
    "sanitize_untrusted_text",
    "wrap_untrusted_block",
    "wrap_untrusted_json_payload",
]
