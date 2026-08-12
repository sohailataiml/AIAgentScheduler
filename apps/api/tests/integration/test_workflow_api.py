"""Workflow CRUD, validation, and immutable publishing over the real HTTP surface."""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient

from tests.integration.workflow_helpers import create_agent, create_workflow, publish

pytestmark = pytest.mark.integration


def linear_definition(agent_a: str, agent_b: str) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "nodes": [
            {"id": "start", "type": "trigger", "config": {}},
            {"id": "researcher", "type": "agent", "config": {"agentId": agent_a}},
            {"id": "writer", "type": "agent", "config": {"agentId": agent_b}},
            {"id": "done", "type": "end", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "researcher"},
            {"id": "e2", "source": "researcher", "target": "writer"},
            {"id": "e3", "source": "writer", "target": "done"},
        ],
        "limits": {"maxNodeExecutions": 20, "maxRunSeconds": 300},
    }


@pytest.fixture
async def two_agents(api_client: AsyncClient, agent_payload: dict[str, Any]) -> tuple[str, str]:
    first = await create_agent(api_client, {**agent_payload, "slug": "researcher"})
    second = await create_agent(api_client, {**agent_payload, "slug": "writer"})
    return first["id"], second["id"]


class TestWorkflowCrud:
    async def test_a_workflow_starts_with_an_empty_unpublished_draft(
        self, api_client: AsyncClient
    ) -> None:
        workflow = await create_workflow(api_client, "blank", {"schemaVersion": 1})

        assert workflow["publishedVersionId"] is None
        assert workflow["latestVersion"] == 0
        assert workflow["draft"]["nodes"] == []
        assert workflow["hasUnpublishedChanges"] is True

    async def test_slug_is_unique_per_workspace(self, api_client: AsyncClient) -> None:
        await create_workflow(api_client, "dupe", {"schemaVersion": 1})

        response = await api_client.post("/api/v1/workflows", json={"slug": "dupe", "name": "Dupe"})

        assert response.status_code == 409

    async def test_saving_the_draft_bumps_the_optimistic_version(
        self, api_client: AsyncClient, two_agents: tuple[str, str]
    ) -> None:
        workflow = await create_workflow(api_client, "flow", {"schemaVersion": 1})

        response = await api_client.patch(
            f"/api/v1/workflows/{workflow['id']}",
            json={"definition": linear_definition(*two_agents), "version": workflow["version"]},
        )

        assert response.status_code == 200
        assert response.json()["version"] == workflow["version"] + 1
        assert len(response.json()["draft"]["nodes"]) == 4

    async def test_a_stale_draft_save_is_rejected(self, api_client: AsyncClient) -> None:
        """Two editors must not silently overwrite each other."""
        workflow = await create_workflow(api_client, "flow", {"schemaVersion": 1})
        await api_client.patch(f"/api/v1/workflows/{workflow['id']}", json={"name": "First writer"})

        response = await api_client.patch(
            f"/api/v1/workflows/{workflow['id']}",
            json={"name": "Second writer", "version": workflow["version"]},
        )

        assert response.status_code == 409
        assert response.json()["details"]["currentVersion"] == workflow["version"] + 1

    async def test_an_invalid_draft_can_still_be_saved(self, api_client: AsyncClient) -> None:
        """Drafts are work in progress; only publishing enforces the rules."""
        workflow = await create_workflow(api_client, "flow", {"schemaVersion": 1})

        response = await api_client.patch(
            f"/api/v1/workflows/{workflow['id']}",
            json={
                "definition": {
                    "schemaVersion": 1,
                    "nodes": [{"id": "a", "type": "agent", "config": {}}],
                    "edges": [],
                }
            },
        )

        assert response.status_code == 200

    async def test_archiving_hides_the_workflow_from_the_default_list(
        self, api_client: AsyncClient
    ) -> None:
        workflow = await create_workflow(api_client, "flow", {"schemaVersion": 1})

        await api_client.delete(f"/api/v1/workflows/{workflow['id']}")
        default = await api_client.get("/api/v1/workflows")
        including = await api_client.get("/api/v1/workflows", params={"includeArchived": True})

        assert default.json()["total"] == 0
        assert including.json()["total"] == 1


class TestValidation:
    async def test_a_valid_graph_reports_no_errors(
        self, api_client: AsyncClient, two_agents: tuple[str, str]
    ) -> None:
        workflow = await create_workflow(api_client, "flow", linear_definition(*two_agents))

        response = await api_client.post(f"/api/v1/workflows/{workflow['id']}/validate", json={})

        assert response.status_code == 200
        assert response.json()["valid"] is True

    async def test_issues_name_the_node_or_edge_for_the_editor(
        self, api_client: AsyncClient
    ) -> None:
        workflow = await create_workflow(
            api_client,
            "broken",
            {
                "schemaVersion": 1,
                "nodes": [
                    {"id": "start", "type": "trigger", "config": {}},
                    {"id": "done", "type": "end", "config": {}},
                ],
                "edges": [
                    {"id": "e1", "source": "start", "target": "done"},
                    {"id": "e2", "source": "done", "target": "ghost"},
                ],
            },
        )

        response = await api_client.post(f"/api/v1/workflows/{workflow['id']}/validate", json={})

        body = response.json()
        assert body["valid"] is False
        dangling = next(issue for issue in body["issues"] if issue["code"] == "dangling_edge")
        assert dangling["edgeId"] == "e2"

    async def test_a_candidate_definition_can_be_checked_without_saving(
        self, api_client: AsyncClient, two_agents: tuple[str, str]
    ) -> None:
        """The editor validates the on-canvas graph before autosave has run."""
        workflow = await create_workflow(api_client, "flow", {"schemaVersion": 1})

        response = await api_client.post(
            f"/api/v1/workflows/{workflow['id']}/validate",
            json={"definition": linear_definition(*two_agents)},
        )
        reloaded = await api_client.get(f"/api/v1/workflows/{workflow['id']}")

        assert response.json()["valid"] is True
        assert reloaded.json()["draft"]["nodes"] == []

    async def test_a_disabled_agent_invalidates_the_graph(
        self, api_client: AsyncClient, two_agents: tuple[str, str]
    ) -> None:
        agent_a, _ = two_agents
        await api_client.patch(f"/api/v1/agents/{agent_a}", json={"status": "disabled"})
        workflow = await create_workflow(api_client, "flow", linear_definition(*two_agents))

        response = await api_client.post(f"/api/v1/workflows/{workflow['id']}/validate", json={})

        codes = {issue["code"] for issue in response.json()["issues"]}
        assert "agent_not_active" in codes


class TestPublishing:
    async def test_publishing_creates_version_one(
        self, api_client: AsyncClient, two_agents: tuple[str, str]
    ) -> None:
        workflow = await create_workflow(api_client, "flow", linear_definition(*two_agents))

        published = await publish(api_client, workflow["id"])

        assert published["created"] is True
        assert published["version"]["version"] == 1
        assert published["version"]["definitionHash"]

    async def test_publishing_an_invalid_graph_returns_the_full_report(
        self, api_client: AsyncClient
    ) -> None:
        workflow = await create_workflow(
            api_client,
            "broken",
            {
                "schemaVersion": 1,
                "nodes": [{"id": "start", "type": "trigger", "config": {}}],
                "edges": [],
            },
        )

        response = await api_client.post(f"/api/v1/workflows/{workflow['id']}/publish", json={})

        assert response.status_code == 422
        details = response.json()["details"]
        assert details["valid"] is False
        assert any(issue["code"] == "missing_terminal_node" for issue in details["issues"])

    async def test_republishing_an_unchanged_draft_reuses_the_version(
        self, api_client: AsyncClient, two_agents: tuple[str, str]
    ) -> None:
        workflow = await create_workflow(api_client, "flow", linear_definition(*two_agents))
        first = await publish(api_client, workflow["id"])

        second = await publish(api_client, workflow["id"])

        assert second["created"] is False
        assert second["version"]["id"] == first["version"]["id"]

    async def test_editing_after_publish_creates_a_second_version(
        self, api_client: AsyncClient, two_agents: tuple[str, str]
    ) -> None:
        workflow = await create_workflow(api_client, "flow", linear_definition(*two_agents))
        first = await publish(api_client, workflow["id"])

        changed = linear_definition(*two_agents)
        changed["limits"]["maxRunSeconds"] = 600
        await api_client.patch(f"/api/v1/workflows/{workflow['id']}", json={"definition": changed})
        second = await publish(api_client, workflow["id"])

        assert second["version"]["version"] == 2
        assert second["version"]["id"] != first["version"]["id"]

    async def test_a_published_version_is_never_mutated_by_later_edits(
        self, api_client: AsyncClient, two_agents: tuple[str, str]
    ) -> None:
        """The whole point of versioning: a run stays explainable afterwards."""
        workflow = await create_workflow(api_client, "flow", linear_definition(*two_agents))
        published = await publish(api_client, workflow["id"])
        original_nodes = len(published["version"]["definition"]["nodes"])

        stripped = linear_definition(*two_agents)
        stripped["nodes"] = stripped["nodes"][:2]
        stripped["edges"] = stripped["edges"][:1]
        await api_client.patch(f"/api/v1/workflows/{workflow['id']}", json={"definition": stripped})

        detail = await api_client.get(f"/api/v1/workflows/{workflow['id']}")
        body = detail.json()
        assert len(body["published"]["definition"]["nodes"]) == original_nodes
        assert len(body["draft"]["nodes"]) == 2
        assert body["hasUnpublishedChanges"] is True

    async def test_the_detail_view_lists_every_version(
        self, api_client: AsyncClient, two_agents: tuple[str, str]
    ) -> None:
        workflow = await create_workflow(api_client, "flow", linear_definition(*two_agents))
        await publish(api_client, workflow["id"])
        changed = linear_definition(*two_agents)
        changed["limits"]["maxRunSeconds"] = 600
        await api_client.patch(f"/api/v1/workflows/{workflow['id']}", json={"definition": changed})
        await publish(api_client, workflow["id"])

        detail = await api_client.get(f"/api/v1/workflows/{workflow['id']}")

        assert [version["version"] for version in detail.json()["versions"]] == [2, 1]


class TestRunCreationGuards:
    async def test_an_unpublished_workflow_cannot_be_run(self, api_client: AsyncClient) -> None:
        workflow = await create_workflow(api_client, "flow", {"schemaVersion": 1})

        response = await api_client.post(
            f"/api/v1/workflows/{workflow['id']}/runs", json={"input": "hello"}
        )

        assert response.status_code == 409
        assert "published version" in response.json()["message"]

    async def test_the_run_references_the_published_version(
        self, api_client: AsyncClient, two_agents: tuple[str, str]
    ) -> None:
        workflow = await create_workflow(api_client, "flow", linear_definition(*two_agents))
        published = await publish(api_client, workflow["id"])

        response = await api_client.post(
            f"/api/v1/workflows/{workflow['id']}/runs", json={"input": "hello"}
        )

        body = response.json()
        assert response.status_code == 202
        assert body["workflowVersionId"] == published["version"]["id"]
        assert body["version"] == 1
