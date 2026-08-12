from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from yuno.domain.backoff import BASE_DELAY_SECONDS, MAX_DELAY_SECONDS, backoff_seconds
from yuno.domain.enums import MisfirePolicy
from yuno.domain.scheduling import catch_up, next_fire_at


class TestNextFireAt:
    def test_returns_utc(self) -> None:
        result = next_fire_at("0 9 * * *", "Europe/Berlin", after=datetime(2026, 3, 1, tzinfo=UTC))

        assert result.tzinfo is UTC

    def test_respects_the_configured_timezone(self) -> None:
        """09:00 Berlin in winter is 08:00 UTC."""
        result = next_fire_at(
            "0 9 * * *", "Europe/Berlin", after=datetime(2026, 1, 10, 0, 0, tzinfo=UTC)
        )

        assert result == datetime(2026, 1, 10, 8, 0, tzinfo=UTC)

    def test_dst_keeps_local_wall_clock_time(self) -> None:
        """After the spring shift, the same local hour is one UTC hour earlier."""
        summer = next_fire_at(
            "0 9 * * *", "Europe/Berlin", after=datetime(2026, 7, 10, 0, 0, tzinfo=UTC)
        )

        assert summer == datetime(2026, 7, 10, 7, 0, tzinfo=UTC)
        assert summer.astimezone(ZoneInfo("Europe/Berlin")).hour == 9

    def test_is_strictly_after_the_reference_point(self) -> None:
        exact = datetime(2026, 1, 10, 9, 0, tzinfo=UTC)

        result = next_fire_at("0 9 * * *", "UTC", after=exact)

        assert result == exact + timedelta(days=1)

    def test_treats_a_naive_datetime_as_utc(self) -> None:
        naive = next_fire_at("0 9 * * *", "UTC", after=datetime(2026, 1, 10, 0, 0))
        aware = next_fire_at("0 9 * * *", "UTC", after=datetime(2026, 1, 10, 0, 0, tzinfo=UTC))

        assert naive == aware


class TestCatchUp:
    def test_a_schedule_that_never_fired_only_gets_a_cursor(self) -> None:
        occurrence, upcoming = catch_up(
            "*/5 * * * *", "UTC", last_fire_at=None, now=datetime(2026, 1, 10, 9, 2, tzinfo=UTC)
        )

        assert occurrence is None
        assert upcoming == datetime(2026, 1, 10, 9, 5, tzinfo=UTC)

    def test_fire_once_replays_only_the_most_recent_miss(self) -> None:
        """An hour of downtime must not enqueue twelve runs."""
        occurrence, upcoming = catch_up(
            "*/5 * * * *",
            "UTC",
            last_fire_at=datetime(2026, 1, 10, 8, 0, tzinfo=UTC),
            now=datetime(2026, 1, 10, 9, 2, tzinfo=UTC),
        )

        assert occurrence == datetime(2026, 1, 10, 9, 0, tzinfo=UTC)
        assert upcoming == datetime(2026, 1, 10, 9, 5, tzinfo=UTC)

    def test_skip_policy_fires_nothing(self) -> None:
        occurrence, upcoming = catch_up(
            "*/5 * * * *",
            "UTC",
            last_fire_at=datetime(2026, 1, 10, 8, 0, tzinfo=UTC),
            now=datetime(2026, 1, 10, 9, 2, tzinfo=UTC),
            policy=MisfirePolicy.SKIP,
        )

        assert occurrence is None
        assert upcoming == datetime(2026, 1, 10, 9, 5, tzinfo=UTC)

    def test_nothing_missed_means_nothing_to_fire(self) -> None:
        occurrence, _ = catch_up(
            "0 9 * * *",
            "UTC",
            last_fire_at=datetime(2026, 1, 10, 9, 0, tzinfo=UTC),
            now=datetime(2026, 1, 10, 9, 1, tzinfo=UTC),
        )

        assert occurrence is None


class TestBackoff:
    def test_grows_exponentially(self) -> None:
        rng = random.Random(1)
        first = backoff_seconds(1, jitter_ratio=0.0, rng=rng)
        second = backoff_seconds(2, jitter_ratio=0.0, rng=rng)
        third = backoff_seconds(3, jitter_ratio=0.0, rng=rng)

        assert (first, second, third) == (
            BASE_DELAY_SECONDS,
            BASE_DELAY_SECONDS * 2,
            BASE_DELAY_SECONDS * 4,
        )

    def test_is_capped(self) -> None:
        assert backoff_seconds(50, jitter_ratio=0.0) == MAX_DELAY_SECONDS

    def test_jitter_stays_within_the_configured_ratio(self) -> None:
        rng = random.Random(7)
        base = BASE_DELAY_SECONDS * 4

        for _ in range(50):
            delay = backoff_seconds(3, jitter_ratio=0.25, rng=rng)
            assert base * 0.75 <= delay <= base * 1.25

    def test_is_deterministic_for_a_seeded_generator(self) -> None:
        assert backoff_seconds(3, rng=random.Random(42)) == backoff_seconds(
            3, rng=random.Random(42)
        )

    def test_rejects_a_zero_attempt(self) -> None:
        with pytest.raises(ValueError, match="attempt must be >= 1"):
            backoff_seconds(0)
