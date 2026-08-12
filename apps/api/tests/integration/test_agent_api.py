"""Agent CRUD, schedules, and memories through the real HTTP surface."""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient

pytestmark = pytest.mark.integration


async def create_agent(client: AsyncClient, payload: dict[str, Any]) -> dict[str, Any]:
    response = await client.post("/api/v1/agents", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


class TestAgentCrud:
    async def test_create_returns_the_validated_configuration(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)

        assert agent["slug"] == "researcher"
        assert agent["status"] == "active"
        assert agent["version"] == 1
        assert agent["tools"]["allowed"] == ["memory_search"]
        assert agent["memory"]["maxItems"] == 5
        assert agent["persona"]["personaPrompt"] == "You are concise and factual."

    async def test_slug_is_unique_per_workspace(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        await create_agent(api_client, agent_payload)

        response = await api_client.post("/api/v1/agents", json=agent_payload)

        assert response.status_code == 409
        assert response.json()["code"] == "conflict"

    async def test_rejects_a_high_risk_tool(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        payload = {**agent_payload, "tools": {"allowed": ["shell"]}}

        response = await api_client.post("/api/v1/agents", json=payload)

        assert response.status_code == 422
        assert response.json()["code"] == "validation_failed"

    async def test_rejects_a_secret_value_in_runtime_config(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        payload = {**agent_payload, "runtime": {"secretRefs": ["sk-live-not-a-name"]}}

        response = await api_client.post("/api/v1/agents", json=payload)

        assert response.status_code == 422

    async def test_get_returns_a_persisted_agent(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        created = await create_agent(api_client, agent_payload)

        response = await api_client.get(f"/api/v1/agents/{created['id']}")

        assert response.status_code == 200
        assert response.json()["id"] == created["id"]

    async def test_get_unknown_agent_is_a_problem_document(self, api_client: AsyncClient) -> None:
        response = await api_client.get("/api/v1/agents/00000000-0000-0000-0000-00000000dead")

        assert response.status_code == 404
        body = response.json()
        assert body["code"] == "not_found"
        assert body["correlationId"]

    async def test_update_bumps_the_version(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        created = await create_agent(api_client, agent_payload)

        response = await api_client.patch(
            f"/api/v1/agents/{created['id']}",
            json={"name": "Senior Researcher", "version": 1},
        )

        assert response.status_code == 200
        assert response.json()["name"] == "Senior Researcher"
        assert response.json()["version"] == 2

    async def test_stale_version_is_rejected(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        created = await create_agent(api_client, agent_payload)
        await api_client.patch(f"/api/v1/agents/{created['id']}", json={"name": "First"})

        response = await api_client.patch(
            f"/api/v1/agents/{created['id']}", json={"name": "Second", "version": 1}
        )

        assert response.status_code == 409
        assert response.json()["details"]["currentVersion"] == 2

    async def test_delete_archives_rather_than_removing(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        created = await create_agent(api_client, agent_payload)

        archived = await api_client.delete(f"/api/v1/agents/{created['id']}")
        still_readable = await api_client.get(f"/api/v1/agents/{created['id']}")

        assert archived.status_code == 200
        assert archived.json()["status"] == "archived"
        assert still_readable.status_code == 200

    async def test_archived_agents_are_hidden_from_the_default_list(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        created = await create_agent(api_client, agent_payload)
        await api_client.delete(f"/api/v1/agents/{created['id']}")

        default = await api_client.get("/api/v1/agents")
        including = await api_client.get("/api/v1/agents", params={"includeArchived": True})

        assert default.json()["total"] == 0
        assert including.json()["total"] == 1

    async def test_archived_agents_cannot_be_edited(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        created = await create_agent(api_client, agent_payload)
        await api_client.delete(f"/api/v1/agents/{created['id']}")

        response = await api_client.patch(
            f"/api/v1/agents/{created['id']}", json={"name": "Zombie"}
        )

        assert response.status_code == 409

    async def test_list_is_paginated(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        for index in range(3):
            await create_agent(api_client, {**agent_payload, "slug": f"agent-{index}"})

        response = await api_client.get("/api/v1/agents", params={"limit": 2})

        body = response.json()
        assert body["total"] == 3
        assert len(body["items"]) == 2
        assert body["limit"] == 2


class TestSchedules:
    async def test_create_computes_the_next_fire_time(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)

        response = await api_client.post(
            f"/api/v1/agents/{agent['id']}/schedules",
            json={"cron": "0 9 * * 1-5", "timezone": "Europe/Berlin"},
        )

        assert response.status_code == 201
        assert response.json()["nextFireAt"] is not None
        assert response.json()["timezone"] == "Europe/Berlin"

    async def test_a_disabled_schedule_has_no_cursor(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)

        response = await api_client.post(
            f"/api/v1/agents/{agent['id']}/schedules",
            json={"cron": "0 9 * * *", "enabled": False},
        )

        assert response.json()["nextFireAt"] is None

    async def test_rejects_an_invalid_cron(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)

        response = await api_client.post(
            f"/api/v1/agents/{agent['id']}/schedules", json={"cron": "not a cron"}
        )

        assert response.status_code == 422

    async def test_enabling_recomputes_the_cursor(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        created = await api_client.post(
            f"/api/v1/agents/{agent['id']}/schedules",
            json={"cron": "0 9 * * *", "enabled": False},
        )
        schedule_id = created.json()["id"]

        response = await api_client.patch(
            f"/api/v1/schedules/{schedule_id}", json={"enabled": True}
        )

        assert response.json()["nextFireAt"] is not None

    async def test_delete_removes_the_schedule(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        created = await api_client.post(
            f"/api/v1/agents/{agent['id']}/schedules", json={"cron": "0 9 * * *"}
        )

        deleted = await api_client.delete(f"/api/v1/schedules/{created.json()['id']}")
        remaining = await api_client.get(f"/api/v1/agents/{agent['id']}/schedules")

        assert deleted.status_code == 204
        assert remaining.json() == []


class TestMemories:
    async def test_create_records_operator_provenance(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)

        response = await api_client.post(
            f"/api/v1/agents/{agent['id']}/memories",
            json={"content": "Durable queues survive restarts.", "importance": 5},
        )

        assert response.status_code == 201
        assert response.json()["source"] == "operator"
        assert response.json()["scope"] == "agent"

    async def test_memories_are_listable_and_deletable(
        self, api_client: AsyncClient, agent_payload: dict[str, Any]
    ) -> None:
        agent = await create_agent(api_client, agent_payload)
        created = await api_client.post(
            f"/api/v1/agents/{agent['id']}/memories", json={"content": "Remember this."}
        )

        deleted = await api_client.delete(f"/api/v1/memories/{created.json()['id']}")
        listing = await api_client.get(f"/api/v1/agents/{agent['id']}/memories")

        assert deleted.status_code == 204
        assert listing.json()["total"] == 0

    async def test_deleting_an_unknown_memory_is_a_404(self, api_client: AsyncClient) -> None:
        response = await api_client.delete("/api/v1/memories/00000000-0000-0000-0000-00000000dead")

        assert response.status_code == 404
