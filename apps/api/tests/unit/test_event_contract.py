"""The event catalogue is a cross-language contract.

The SSE endpoint sets `event: <type>` on every frame, so a browser has to
subscribe to each type by name. A type the server emits and the client does not
listen for does not fail loudly - it just never appears in the live timeline and
turns up only after a reload, which reads as a flaky UI rather than a missing
subscription.

So the client's list is parsed here and compared to the server's. Adding an
event type on either side without the other fails this test.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from yuno.domain.event_types import ALL_EVENT_TYPES, TERMINAL_RUN_EVENTS

WEB_EVENT_TYPES = Path(__file__).resolve().parents[3] / "web" / "lib" / "events" / "types.ts"


def parse_const(source: str, name: str) -> set[str]:
    """Extract the string literals from one exported const array."""
    match = re.search(rf"export const {name}[^=]*=\s*\[(.*?)\]", source, re.DOTALL)
    if match is None:  # pragma: no cover - the file would be unreadable
        raise AssertionError(f"could not find {name} in {WEB_EVENT_TYPES}")
    return set(re.findall(r"'([^']+)'", match.group(1)))


@pytest.fixture(scope="module")
def web_source() -> str:
    if not WEB_EVENT_TYPES.exists():  # pragma: no cover - checked out together
        pytest.skip(f"{WEB_EVENT_TYPES} is not present")
    return WEB_EVENT_TYPES.read_text(encoding="utf-8")


def test_the_client_subscribes_to_every_event_the_server_emits(web_source: str) -> None:
    client_types = parse_const(web_source, "ALL_EVENT_TYPES")

    missing = ALL_EVENT_TYPES - client_types
    assert not missing, (
        f"{sorted(missing)} are emitted by the server but not subscribed to in "
        f"{WEB_EVENT_TYPES.name}, so they would never reach a live timeline."
    )


def test_the_client_does_not_subscribe_to_events_that_do_not_exist(
    web_source: str,
) -> None:
    client_types = parse_const(web_source, "ALL_EVENT_TYPES")

    extra = client_types - ALL_EVENT_TYPES
    assert not extra, f"{sorted(extra)} are subscribed to but no longer emitted."


def test_the_terminal_event_set_agrees(web_source: str) -> None:
    # The client uses this to decide when a run has finished and the stream can
    # be closed; disagreeing would leave a connection open forever.
    assert parse_const(web_source, "TERMINAL_RUN_EVENTS") == set(TERMINAL_RUN_EVENTS)
