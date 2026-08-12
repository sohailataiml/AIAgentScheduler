"""Every shipped template must survive the real publish-time validator.

A template that installs a graph the platform then refuses to publish is worse
than no template: it looks finished and fails at the moment somebody is
watching. Running the actual validator here is what makes that impossible.
"""

from __future__ import annotations

import uuid

import pytest

from yuno.domain.templates import TEMPLATES, TEMPLATES_BY_SLUG, WorkflowTemplate
from yuno.domain.workflow import WorkflowDefinition
from yuno.domain.workflow_validation import AgentLookup, validate_definition
from yuno.services.channels import single_agent_workflow

ALL = pytest.mark.parametrize("template", TEMPLATES, ids=lambda item: item.slug)


def agent_ids(template: WorkflowTemplate) -> dict[str, str]:
    return {spec.slug: str(uuid.uuid4()) for spec in template.agents}


def lookup(ids: dict[str, str]) -> AgentLookup:
    """Every template agent exists and is active."""
    return AgentLookup(active_ids=set(ids.values()))


class TestTemplateGraphs:
    @ALL
    def test_publishes_without_a_single_validation_issue(self, template: WorkflowTemplate) -> None:
        ids = agent_ids(template)
        definition = WorkflowDefinition.model_validate(template.build(ids))

        report = validate_definition(definition, agents=lookup(ids))

        assert report.is_valid, [issue.message for issue in report.issues]

    @ALL
    def test_every_agent_node_points_at_an_agent_the_template_creates(
        self, template: WorkflowTemplate
    ) -> None:
        ids = agent_ids(template)
        definition = WorkflowDefinition.model_validate(template.build(ids))

        referenced = {
            str(node.config.get("agentId"))
            for node in definition.nodes
            if node.type.value == "agent"
        }
        assert referenced <= set(ids.values())
        assert referenced, "a template with no agent node is not a template"

    @ALL
    def test_reaches_an_end_node(self, template: WorkflowTemplate) -> None:
        definition = WorkflowDefinition.model_validate(template.build(agent_ids(template)))

        assert any(node.type.value == "end" for node in definition.nodes)

    @ALL
    def test_every_agent_has_a_real_persona(self, template: WorkflowTemplate) -> None:
        # The whole point of shipping templates is that they run and produce
        # something. An empty persona would install a graph of blanks.
        for spec in template.agents:
            persona = spec.payload["persona"]["personaPrompt"]
            assert len(persona) > 120, f"{spec.slug} has a placeholder persona"

    @ALL
    def test_agent_slugs_are_unique_within_the_template(self, template: WorkflowTemplate) -> None:
        slugs = [spec.slug for spec in template.agents]
        assert len(slugs) == len(set(slugs))


class TestCatalogue:
    def test_slugs_are_unique_across_templates(self) -> None:
        slugs = [template.slug for template in TEMPLATES]
        assert len(slugs) == len(set(slugs))
        assert set(slugs) == set(TEMPLATES_BY_SLUG)

    def test_the_two_required_pipelines_are_present(self) -> None:
        assert "research-pipeline" in TEMPLATES_BY_SLUG
        assert "development-pipeline" in TEMPLATES_BY_SLUG

    def test_every_template_explains_itself(self) -> None:
        for template in TEMPLATES:
            assert template.summary
            assert len(template.description) > 80
            assert template.highlights

    def test_agents_shared_between_templates_agree_on_their_definition(self) -> None:
        # Installing two templates that both claim `writer` with different
        # personas would silently give one of them the other's agent.
        seen: dict[str, dict[str, object]] = {}
        for template in TEMPLATES:
            for spec in template.agents:
                if spec.slug in seen:
                    assert seen[spec.slug] == spec.payload, (
                        f"{spec.slug} is defined differently in two templates"
                    )
                seen[spec.slug] = spec.payload


class TestPipelineShapes:
    def test_research_pipeline_loops_back_to_research(self) -> None:
        template = TEMPLATES_BY_SLUG["research-pipeline"]
        definition = WorkflowDefinition.model_validate(template.build(agent_ids(template)))

        loops = [edge for edge in definition.edges if edge.loop is not None]
        assert len(loops) == 1
        assert loops[0].target == "research"
        assert loops[0].loop is not None
        assert loops[0].loop.max_iterations == 3

    def test_development_pipeline_loops_back_to_implementation_not_planning(self) -> None:
        # A review finding is usually an implementation defect; re-planning
        # would discard work that was already correct.
        template = TEMPLATES_BY_SLUG["development-pipeline"]
        definition = WorkflowDefinition.model_validate(template.build(agent_ids(template)))

        loops = [edge for edge in definition.edges if edge.loop is not None]
        assert [edge.target for edge in loops] == ["implement"]

    def test_incident_response_runs_two_branches_into_a_merge(self) -> None:
        template = TEMPLATES_BY_SLUG["incident-response"]
        definition = WorkflowDefinition.model_validate(template.build(agent_ids(template)))

        merges = [node for node in definition.nodes if node.type.value == "merge"]
        assert len(merges) == 1
        inbound = [edge for edge in definition.edges if edge.target == merges[0].id]
        assert len(inbound) == 2

    def test_customer_support_redacts_card_shaped_numbers(self) -> None:
        template = TEMPLATES_BY_SLUG["customer-support"]
        responder = next(spec for spec in template.agents if spec.slug == "support-responder")

        guardrails = responder.payload["guardrails"]
        assert guardrails["onProhibitedOutput"] == "redact"
        assert guardrails["prohibitedOutputPatterns"]


class TestGeneratedChannelWorkflow:
    """The graph created when an agent is assigned to a channel."""

    def test_validates_like_any_other_workflow(self) -> None:
        agent_id = str(uuid.uuid4())
        definition = WorkflowDefinition.model_validate(
            single_agent_workflow(agent_id, "Researcher")
        )

        report = validate_definition(definition, agents=AgentLookup(active_ids={agent_id}))

        assert report.is_valid, [issue.message for issue in report.issues]

    def test_ends_in_a_channel_reply(self) -> None:
        # Without this the agent would answer into the void and the chat would
        # simply never hear back.
        definition = WorkflowDefinition.model_validate(
            single_agent_workflow(str(uuid.uuid4()), "Researcher")
        )

        assert any(node.type.value == "telegram_output" for node in definition.nodes)

    def test_takes_the_chat_from_the_trigger(self) -> None:
        definition = WorkflowDefinition.model_validate(
            single_agent_workflow(str(uuid.uuid4()), "Researcher")
        )
        reply = next(node for node in definition.nodes if node.type.value == "telegram_output")

        assert reply.config["chatSource"] == "trigger"
