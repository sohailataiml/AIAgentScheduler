from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from yuno.domain.enums import MisfirePolicy, ScheduleKind
from yuno.domain.scheduling import ScheduleSpec, advance, plan

NOON = datetime(2026, 3, 4, 12, 0, tzinfo=UTC)


def every_minute() -> ScheduleSpec:
    return ScheduleSpec(kind=ScheduleKind.CRON, cron="* * * * *", timezone="UTC")


def every_60s(policy: MisfirePolicy = MisfirePolicy.FIRE_ONCE) -> ScheduleSpec:
    return ScheduleSpec(kind=ScheduleKind.INTERVAL, interval_seconds=60, misfire_policy=policy)


class TestAdvance:
    def test_cron_returns_the_next_matching_minute(self) -> None:
        assert advance(every_minute(), after=NOON) == NOON + timedelta(minutes=1)

    def test_interval_adds_its_period(self) -> None:
        spec = ScheduleSpec(kind=ScheduleKind.INTERVAL, interval_seconds=300)

        assert advance(spec, after=NOON) == NOON + timedelta(minutes=5)

    def test_one_shot_returns_its_moment_once_and_then_nothing(self) -> None:
        target = NOON + timedelta(hours=1)
        spec = ScheduleSpec(kind=ScheduleKind.ONE_SHOT, run_at=target)

        assert advance(spec, after=NOON) == target
        assert advance(spec, after=target) is None

    def test_cron_respects_the_schedule_timezone(self) -> None:
        spec = ScheduleSpec(kind=ScheduleKind.CRON, cron="0 9 * * *", timezone="Asia/Tokyo")

        # 09:00 in Tokyo is 00:00 UTC.
        assert advance(spec, after=NOON).hour == 0

    def test_interval_without_a_period_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="interval_seconds"):
            advance(ScheduleSpec(kind=ScheduleKind.INTERVAL), after=NOON)

    def test_one_shot_without_a_moment_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="run_at"):
            advance(ScheduleSpec(kind=ScheduleKind.ONE_SHOT), after=NOON)


class TestPlan:
    def test_no_cursor_only_establishes_one(self) -> None:
        result = plan(every_minute(), cursor=None, now=NOON)

        assert result.occurrences == ()
        assert result.next_fire_at == NOON + timedelta(minutes=1)

    def test_a_future_cursor_plans_nothing_yet(self) -> None:
        cursor = NOON + timedelta(minutes=5)

        result = plan(every_minute(), cursor=cursor, now=NOON)

        assert result.occurrences == ()
        assert result.next_fire_at == cursor

    def test_a_slightly_late_pickup_is_not_a_misfire(self) -> None:
        # The poller runs seven seconds after the instant. That must fire under
        # any policy; treating it as a misfire would drop ordinary firings.
        cursor = NOON
        for policy in (MisfirePolicy.FIRE_ONCE, MisfirePolicy.SKIP):
            result = plan(every_60s(policy), cursor=cursor, now=NOON + timedelta(seconds=7))

            assert len(result.occurrences) == 1
            assert result.occurrences[0].fire is True
            assert result.occurrences[0].scheduled_for == NOON

    def test_fire_once_runs_only_the_most_recent_of_a_missed_window(self) -> None:
        # Down for five minutes: five instants are overdue.
        result = plan(
            every_60s(MisfirePolicy.FIRE_ONCE),
            cursor=NOON,
            now=NOON + timedelta(minutes=5),
        )

        fired = [o for o in result.occurrences if o.fire]
        skipped = [o for o in result.occurrences if not o.fire]
        assert len(fired) == 1
        assert fired[0].scheduled_for == NOON + timedelta(minutes=5)
        assert len(skipped) == 5
        assert all(o.reason == "misfire" for o in skipped)

    def test_skip_runs_none_of_a_missed_window(self) -> None:
        result = plan(every_60s(MisfirePolicy.SKIP), cursor=NOON, now=NOON + timedelta(minutes=5))

        assert result.occurrences
        assert not any(o.fire for o in result.occurrences)
        assert all(o.reason == "misfire" for o in result.occurrences)

    def test_every_missed_instant_is_still_recorded(self) -> None:
        # An operator has to be able to see what did not run, so the skipped
        # instants are returned rather than silently dropped.
        result = plan(every_60s(MisfirePolicy.SKIP), cursor=NOON, now=NOON + timedelta(minutes=3))

        assert [o.scheduled_for for o in result.occurrences] == [
            NOON + timedelta(minutes=offset) for offset in range(4)
        ]

    def test_lookahead_includes_instants_that_are_not_yet_due(self) -> None:
        result = plan(every_60s(), cursor=NOON, now=NOON, lookahead_seconds=120)

        assert len(result.occurrences) == 3
        assert all(o.fire for o in result.occurrences)

    def test_the_cursor_advances_past_everything_planned(self) -> None:
        result = plan(every_60s(), cursor=NOON, now=NOON + timedelta(minutes=5))

        assert result.next_fire_at == NOON + timedelta(minutes=6)
        assert result.next_fire_at > max(o.scheduled_for for o in result.occurrences)

    def test_planning_is_bounded_so_a_fast_interval_cannot_flood(self) -> None:
        spec = ScheduleSpec(kind=ScheduleKind.INTERVAL, interval_seconds=30)

        result = plan(spec, cursor=NOON, now=NOON + timedelta(days=1), limit=10)

        assert len(result.occurrences) == 10

    def test_a_one_shot_is_exhausted_after_its_occurrence(self) -> None:
        target = NOON - timedelta(minutes=1)
        spec = ScheduleSpec(kind=ScheduleKind.ONE_SHOT, run_at=target)

        result = plan(spec, cursor=target, now=NOON)

        assert result.exhausted is True
        assert result.next_fire_at is None
        assert [o.scheduled_for for o in result.occurrences] == [target]

    def test_replanning_from_the_new_cursor_produces_no_duplicates(self) -> None:
        first = plan(every_60s(), cursor=NOON, now=NOON + timedelta(minutes=2))

        second = plan(every_60s(), cursor=first.next_fire_at, now=NOON + timedelta(minutes=2))

        assert second.occurrences == ()

    def test_naive_datetimes_are_treated_as_utc(self) -> None:
        naive = NOON.replace(tzinfo=None)

        result = plan(every_60s(), cursor=naive, now=NOON + timedelta(seconds=5))

        assert result.occurrences[0].scheduled_for == NOON
