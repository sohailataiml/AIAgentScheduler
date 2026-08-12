"""Schedule evaluation.

Occurrences are computed in the schedule's own timezone and stored in UTC, so a
DST shift moves the UTC instant while keeping the local wall-clock time the
operator configured.

Everything here is pure. Deciding *which* instants are due is separable from
firing them, and keeping it that way is what lets the exactly-once behaviour be
tested without a clock, a database, or a worker.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from croniter import croniter

from yuno.domain.enums import MisfirePolicy, ScheduleKind

MAX_PLANNED_OCCURRENCES = 32
"""Ceiling per planning pass, so a fast interval cannot flood the table."""


def next_fire_at(cron: str, timezone: str, *, after: datetime) -> datetime:
    """The first occurrence strictly after `after`, returned in UTC."""
    zone = ZoneInfo(timezone)
    local_after = _as_utc(after).astimezone(zone)
    iterator = croniter(cron, local_after)
    local_next: datetime = iterator.get_next(datetime)
    return local_next.astimezone(UTC)


def catch_up(
    cron: str,
    timezone: str,
    *,
    last_fire_at: datetime | None,
    now: datetime,
    policy: MisfirePolicy = MisfirePolicy.FIRE_ONCE,
) -> tuple[datetime | None, datetime]:
    """Resolve a missed window.

    Returns `(occurrence_to_fire, next_fire_at)`. A schedule that was down for
    an hour must not replay every missed minute: `fire_once` fires the most
    recent missed occurrence only, and `skip` fires none.
    """
    moment = _as_utc(now)
    if last_fire_at is None:
        return None, next_fire_at(cron, timezone, after=moment)

    previous = _as_utc(last_fire_at)
    missed: datetime | None = None
    cursor = previous
    while True:
        candidate = next_fire_at(cron, timezone, after=cursor)
        if candidate > moment:
            break
        missed = candidate
        cursor = candidate

    if missed is None:
        return None, next_fire_at(cron, timezone, after=moment)

    upcoming = next_fire_at(cron, timezone, after=missed)
    if policy is MisfirePolicy.SKIP:
        return None, upcoming
    return missed, upcoming


@dataclass(frozen=True, slots=True)
class ScheduleSpec:
    """The parts of a schedule that decide when it fires.

    A value object rather than the ORM row, so planning can be exercised
    directly and the rules stay independent of persistence.
    """

    kind: ScheduleKind
    cron: str = ""
    timezone: str = "UTC"
    interval_seconds: int | None = None
    run_at: datetime | None = None
    misfire_policy: MisfirePolicy = MisfirePolicy.FIRE_ONCE


@dataclass(frozen=True, slots=True)
class PlannedOccurrence:
    """One instant a schedule should produce, and whether it should run.

    A missed instant under `skip` is still planned - as `fire=False` - because
    "we deliberately did not run this" is an answer an operator needs, and it
    can only be given if the instant was recorded.
    """

    scheduled_for: datetime
    fire: bool = True
    reason: str = ""


@dataclass(frozen=True, slots=True)
class SchedulePlan:
    occurrences: tuple[PlannedOccurrence, ...]
    next_fire_at: datetime | None
    exhausted: bool = False
    """True for a one-shot that has now produced its only occurrence."""


def advance(spec: ScheduleSpec, *, after: datetime) -> datetime | None:
    """The first instant strictly after `after`, in UTC.

    None means the schedule has no future: a one-shot whose moment has passed.
    """
    moment = _as_utc(after)
    if spec.kind is ScheduleKind.CRON:
        return next_fire_at(spec.cron, spec.timezone, after=moment)
    if spec.kind is ScheduleKind.INTERVAL:
        if not spec.interval_seconds:
            raise ValueError("an interval schedule needs interval_seconds")
        return moment + timedelta(seconds=spec.interval_seconds)
    if spec.run_at is None:
        raise ValueError("a one-shot schedule needs run_at")
    target = _as_utc(spec.run_at)
    return target if target > moment else None


def plan(
    spec: ScheduleSpec,
    *,
    cursor: datetime | None,
    now: datetime,
    lookahead_seconds: int = 0,
    limit: int = MAX_PLANNED_OCCURRENCES,
) -> SchedulePlan:
    """Every instant this schedule owes, from `cursor` up to now + lookahead.

    `cursor` is the schedule's stored `next_fire_at`.

    One overdue instant is not a misfire - a poller that runs every fifteen
    seconds always picks up a firing slightly late, and that must still fire
    under any policy. A *missed window* is two or more overdue instants, which
    can only mean the platform was down. Then the misfire policy decides:
    `fire_once` runs the most recent and drops the rest, `skip` runs none.
    Dropped instants are still returned, with `fire=False`, because "we
    deliberately did not run this" is only answerable if it was recorded.
    """
    moment = _as_utc(now)
    horizon = moment + timedelta(seconds=max(0, lookahead_seconds))

    if cursor is None:
        return SchedulePlan(occurrences=(), next_fire_at=advance(spec, after=moment))

    instants: list[datetime] = []
    pointer: datetime | None = _as_utc(cursor)
    exhausted = False
    while pointer is not None and pointer <= horizon and len(instants) < limit:
        instants.append(pointer)
        pointer = advance(spec, after=pointer)
        if pointer is None:
            exhausted = True

    if not instants:
        return SchedulePlan(occurrences=(), next_fire_at=pointer, exhausted=exhausted)

    # "Due" means at or before now. The last due instant is the current firing,
    # however late the poller was; anything earlier is a window that was missed.
    due = [instant for instant in instants if instant <= moment]
    missed_window = len(due) > 1
    current = due[-1] if due else None

    planned = tuple(
        _decide(
            instant,
            moment=moment,
            current=current,
            missed_window=missed_window,
            policy=spec.misfire_policy,
        )
        for instant in instants
    )
    return SchedulePlan(occurrences=planned, next_fire_at=pointer, exhausted=exhausted)


def _decide(
    instant: datetime,
    *,
    moment: datetime,
    current: datetime | None,
    missed_window: bool,
    policy: MisfirePolicy,
) -> PlannedOccurrence:
    if not missed_window or instant > moment:
        # Either nothing was missed, or this instant is still in the future and
        # only appears because of the lookahead.
        return PlannedOccurrence(scheduled_for=instant)
    if instant != current:
        # An earlier instant from a window the platform was down for. Neither
        # policy replays these.
        return PlannedOccurrence(scheduled_for=instant, fire=False, reason="misfire")
    fire = policy is MisfirePolicy.FIRE_ONCE
    return PlannedOccurrence(scheduled_for=instant, fire=fire, reason="" if fire else "misfire")


def _as_utc(moment: datetime) -> datetime:
    """Treat a naive datetime as UTC; never silently use the server's zone."""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


__all__ = [
    "MAX_PLANNED_OCCURRENCES",
    "PlannedOccurrence",
    "SchedulePlan",
    "ScheduleSpec",
    "advance",
    "catch_up",
    "next_fire_at",
    "plan",
]
