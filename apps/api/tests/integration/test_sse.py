"""Server-sent events: durable replay, reconnection, and no duplicates.

Correctness comes from PostgreSQL sequence numbers, so these tests deliberately
never rely on a Redis notification arriving.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from httpx import AsyncClient

from yuno.core.config import Settings
from yuno.domain import event_types
from yuno.runtimes.fake import FakeRuntimeAdapter
from yuno.services.execution import ExecutionService

pytestmark = pytest.mark.integration


async def create_agent(client: AsyncClient, payload: dict[str, Any]) -> dict[str, Any]:
    response = await client.post("/api/v1/agents", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def run_a_turn(
    client: AsyncClient, payload: dict[str, Any], settings: Settings
) -> dict[str, Any]:
    agent = await create_agent(client, payload)
    accepted = await client.post(
        f"/api/v1/agents/{agent['id']}/test-turn", json={"input": "Explain durable queues"}
    )
    body = accepted.json()
    await ExecutionService(settings, FakeRuntimeAdapter()).execute(uuid.UUID(body["runNodeId"]))
    return body


def parse_frames(payload: str) -> list[dict[str, str]]:
    """Parse an SSE body into `{id, event, data}` dicts."""
    frames: list[dict[str, str]] = []
    for block in payload.split("\n\n"):
        if not block.strip() or block.lstrip().startswith(":"):
            continue
        frame: dict[str, str] = {}
        for line in block.splitlines():
            if line.startswith("id: "):
                frame["id"] = line[4:]
            elif line.startswith("event: "):
                frame["event"] = line[7:]
            elif line.startswith("data: "):
                frame["data"] = line[6:]
        if frame:
            frames.append(frame)
    return frames


class TestReplay:
    async def test_a_finished_run_replays_its_whole_history(
        self, api_client: AsyncClient, agent_payload: dict[str, Any], integration_settings: Settings
    ) -> None:
        run = await run_a_turn(api_client, agent_payload, integration_settings)

        async with api_client.stream(
            "GET", "/api/v1/events/stream", params={"runId": run["runId"]}
        ) as response:
            body = "".join([chunk async for chunk in response.aiter_text()])

        frames = parse_frames(body)
        assert frames[0]["event"] == event_types.RUN_CREATED
        assert frames[-1]["event"] == event_types.RUN_SUCCEEDED
        assert all(frame["id"].isdigit() for frame in frames)

    async def test_frame_ids_increase_monotonically(
        self, api_client: AsyncClient, agent_payload: dict[str, Any], integration_settings: Settings
    ) -> None:
        run = await run_a_turn(api_client, agent_payload, integration_settings)

        async with api_client.stream(
            "GET", "/api/v1/events/stream", params={"runId": run["runId"]}
        ) as response:
            frames = parse_frames("".join([chunk async for chunk in response.aiter_text()]))

        ids = [int(frame["id"]) for frame in frames]
        assert ids == sorted(ids)
        assert len(set(ids)) == len(ids)

    async def test_last_event_id_resumes_without_repeating(
        self, api_client: AsyncClient, agent_payload: dict[str, Any], integration_settings: Settings
    ) -> None:
        """The exact reconnect path a browser takes after a dropped connection."""
        run = await run_a_turn(api_client, agent_payload, integration_settings)

        async with api_client.stream(
            "GET", "/api/v1/events/stream", params={"runId": run["runId"]}
        ) as first:
            everything = parse_frames("".join([chunk async for chunk in first.aiter_text()]))

        resume_from = everything[2]["id"]
        async with api_client.stream(
            "GET",
            "/api/v1/events/stream",
            params={"runId": run["runId"]},
            headers={"Last-Event-ID": resume_from},
        ) as second:
            resumed = parse_frames("".join([chunk async for chunk in second.aiter_text()]))

        assert [frame["id"] for frame in resumed] == [frame["id"] for frame in everything[3:]]

    async def test_after_query_parameter_behaves_like_last_event_id(
        self, api_client: AsyncClient, agent_payload: dict[str, Any], integration_settings: Settings
    ) -> None:
        run = await run_a_turn(api_client, agent_payload, integration_settings)

        async with api_client.stream(
            "GET", "/api/v1/events/stream", params={"runId": run["runId"]}
        ) as first:
            everything = parse_frames("".join([chunk async for chunk in first.aiter_text()]))

        async with api_client.stream(
            "GET",
            "/api/v1/events/stream",
            params={"runId": run["runId"], "after": everything[0]["id"]},
        ) as second:
            resumed = parse_frames("".join([chunk async for chunk in second.aiter_text()]))

        assert [frame["id"] for frame in resumed] == [frame["id"] for frame in everything[1:]]

    async def test_a_malformed_last_event_id_does_not_break_the_stream(
        self, api_client: AsyncClient, agent_payload: dict[str, Any], integration_settings: Settings
    ) -> None:
        run = await run_a_turn(api_client, agent_payload, integration_settings)

        async with api_client.stream(
            "GET",
            "/api/v1/events/stream",
            params={"runId": run["runId"]},
            headers={"Last-Event-ID": "not-a-number"},
        ) as response:
            frames = parse_frames("".join([chunk async for chunk in response.aiter_text()]))

        assert frames[0]["event"] == event_types.RUN_CREATED

    async def test_the_stream_closes_after_a_terminal_event(
        self, api_client: AsyncClient, agent_payload: dict[str, Any], integration_settings: Settings
    ) -> None:
        """A finished run must not hold the connection open indefinitely."""
        run = await run_a_turn(api_client, agent_payload, integration_settings)

        async with api_client.stream(
            "GET", "/api/v1/events/stream", params={"runId": run["runId"]}
        ) as response:
            body = "".join([chunk async for chunk in response.aiter_text()])

        assert ": run complete" in body

    async def test_content_type_and_proxy_headers_are_set(
        self, api_client: AsyncClient, agent_payload: dict[str, Any], integration_settings: Settings
    ) -> None:
        run = await run_a_turn(api_client, agent_payload, integration_settings)

        async with api_client.stream(
            "GET", "/api/v1/events/stream", params={"runId": run["runId"]}
        ) as response:
            assert response.headers["content-type"].startswith("text/event-stream")
            assert response.headers["cache-control"].startswith("no-cache")
            assert response.headers["x-accel-buffering"] == "no"
            await response.aread()

    async def test_streaming_an_unknown_run_is_a_404(self, api_client: AsyncClient) -> None:
        response = await api_client.get(
            "/api/v1/events/stream",
            params={"runId": "00000000-0000-0000-0000-00000000dead"},
        )

        assert response.status_code == 404


class TestEventLogEndpoint:
    async def test_the_rest_log_matches_the_stream(
        self, api_client: AsyncClient, agent_payload: dict[str, Any], integration_settings: Settings
    ) -> None:
        run = await run_a_turn(api_client, agent_payload, integration_settings)

        listed = await api_client.get(f"/api/v1/runs/{run['runId']}/events")
        async with api_client.stream(
            "GET", "/api/v1/events/stream", params={"runId": run["runId"]}
        ) as response:
            frames = parse_frames("".join([chunk async for chunk in response.aiter_text()]))

        assert [event["sequence"] for event in listed.json()] == [
            int(frame["id"]) for frame in frames
        ]

    async def test_after_pages_forward(
        self, api_client: AsyncClient, agent_payload: dict[str, Any], integration_settings: Settings
    ) -> None:
        run = await run_a_turn(api_client, agent_payload, integration_settings)
        everything = (await api_client.get(f"/api/v1/runs/{run['runId']}/events")).json()

        response = await api_client.get(
            f"/api/v1/runs/{run['runId']}/events",
            params={"after": everything[0]["sequence"]},
        )

        assert len(response.json()) == len(everything) - 1

    async def test_payloads_never_contain_raw_secrets(
        self, api_client: AsyncClient, agent_payload: dict[str, Any], integration_settings: Settings
    ) -> None:
        """Events are shown in the UI and shipped to logs; they must stay clean."""
        payload = {
            **agent_payload,
            "runtime": {"secretRefs": ["SEARCH_API_KEY"], "timeoutSeconds": 30},
        }
        agent = await create_agent(api_client, payload)
        accepted = await api_client.post(
            f"/api/v1/agents/{agent['id']}/test-turn", json={"input": "hello"}
        )
        body = accepted.json()
        await ExecutionService(integration_settings, FakeRuntimeAdapter()).execute(
            uuid.UUID(body["runNodeId"])
        )

        events = (await api_client.get(f"/api/v1/runs/{body['runId']}/events")).json()

        serialized = str(events)
        assert "SEARCH_API_KEY" not in serialized
        assert "secretRefs" not in serialized
