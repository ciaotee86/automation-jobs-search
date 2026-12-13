"""Bounded exponential backoff and jitter helpers for queue retries."""

from __future__ import annotations

import random
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Configuration for bounded exponential backoff retries."""

    max_attempts: int = 3
    base_delay_seconds: float = 2.0
    max_delay_seconds: float = 300.0
    exponential_base: float = 2.0
    jitter_ratio: float = 0.25

    def should_retry(self, attempt: int) -> bool:
        return should_retry(attempt, self.max_attempts)

    def next_delay(self, attempt: int, *, rng: random.Random | None = None) -> float:
        return compute_backoff_delay(
            attempt,
            base_delay=self.base_delay_seconds,
            max_delay=self.max_delay_seconds,
            exponential_base=self.exponential_base,
            jitter_ratio=self.jitter_ratio,
            rng=rng,
        )


def should_retry(attempt: int, max_attempts: int) -> bool:
    """Return True when another retry attempt is permitted within bounds."""
    return attempt < max_attempts


def compute_backoff_delay(
    attempt: int,
    *,
    base_delay: float = 2.0,
    max_delay: float = 300.0,
    exponential_base: float = 2.0,
    jitter_ratio: float = 0.25,
    rng: random.Random | None = None,
) -> float:
    """Compute bounded exponential backoff delay in seconds with symmetric jitter."""
    if attempt <= 0:
        attempt = 1
    safe_base = max(0.0, base_delay)
    safe_max = max(safe_base, max_delay)
    safe_jitter = max(0.0, min(1.0, jitter_ratio))

    exponent = max(0, attempt - 1)
    raw_delay = min(safe_max, safe_base * (exponential_base**exponent))

    if safe_jitter == 0.0 or raw_delay == 0.0:
        return round(raw_delay, 3)

    generator = rng or random.SystemRandom()
    low = max(0.0, raw_delay * (1.0 - safe_jitter))
    high = min(safe_max, raw_delay * (1.0 + safe_jitter))
    return round(generator.uniform(low, high), 3)
