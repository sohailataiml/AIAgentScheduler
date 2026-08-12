"""Retry backoff.

The business attempt count and next availability live in PostgreSQL, not in the
queue. ARQ's own retry counter is deliberately not used for this.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

BASE_DELAY_SECONDS = 2.0
MAX_DELAY_SECONDS = 300.0
JITTER_RATIO = 0.25


def backoff_seconds(
    attempt: int,
    *,
    base: float = BASE_DELAY_SECONDS,
    maximum: float = MAX_DELAY_SECONDS,
    jitter_ratio: float = JITTER_RATIO,
    rng: random.Random | None = None,
) -> float:
    """Exponential backoff with bounded jitter.

    `attempt` is the number of attempts already made (1 after the first
    failure). Jitter spreads a thundering herd of simultaneous retries; pass an
    `rng` with a fixed seed to make it deterministic in tests.
    """
    if attempt < 1:
        raise ValueError("attempt must be >= 1")

    raw: float = min(base * (2.0 ** (attempt - 1)), maximum)
    spread: float = raw * jitter_ratio
    generator = rng or random
    jitter: float = generator.uniform(-spread, spread)
    return max(0.0, raw + jitter)


def next_attempt_at(
    attempt: int,
    *,
    now: datetime | None = None,
    rng: random.Random | None = None,
) -> datetime:
    moment = now or datetime.now(UTC)
    return moment + timedelta(seconds=backoff_seconds(attempt, rng=rng))


__all__ = [
    "BASE_DELAY_SECONDS",
    "JITTER_RATIO",
    "MAX_DELAY_SECONDS",
    "backoff_seconds",
    "next_attempt_at",
]
