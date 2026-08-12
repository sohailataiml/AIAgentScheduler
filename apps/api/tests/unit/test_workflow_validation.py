from __future__ import annotations

import pytest

from tests.unit.workflow_fixtures import (
    AGENT_A,
    AGENT_B,
    APPROVE,
    REJECT,
    build,
    edge,
    linear,
    node,
    parallel_merge,
    rejection_loop,
)
from yuno.domain.workflow_graph import analyse
from yuno.domain.workflow_validation import (
    AgentLookup,
    ValidationReport,
    validate_definition,
)

ACTIVE_AGENTS = AgentLookup({AGENT_A, AGENT_B})


def codes(report: ValidationReport) -> set[str]:
    return {issue.code for issue in report.errors}


class TestValidGraphs:
    def test_a_linear_two_agent_workflow_is_valid(self) -> None:
        report = validate_definition(linear(), agents=ACTIVE_AGENTS)

        assert report.is_valid, codes(report)

    def test_a_bounded_rejection_loop_is_valid(self) -> None:
        report = validate_definition(rejection_loop(), agents=ACTIVE_AGENTS)

        assert report.is_valid, codes(report)

    def test_a_parallel_merge_workflow_is_valid(self) -> None:
        report = validate_definition(parallel_merge(), agents=ACTIVE_AGENTS)

        assert report.is_valid, codes(report)

    def test_a_valid_graph_may_still_carry_warnings(self) -> None:
        """Warnings inform the editor without blocking publish."""
        definition = build(
            [
                node("start", "trigger"),
                node("pick", "router"),
                node("left", "agent", agentId=AGENT_A),
                node("right", "agent", agentId=AGENT_B),
                node("done", "end"),
            ],
            [
                edge("e1", "start", "pick"),
                edge("e2", "pick", "left", condition=REJECT),
                edge(
                    "e3",
                    "pick",
                    "right",
                    condition={
                        "type": "expression",
                        "path": "$.output.data.decision",
                        "operator": "eq",
                        "value": "approve",
                    },
                ),
                edge("e4", "left", "done"),
                edge("e5", "right", "done"),
            ],
        )

        report = validate_definition(definition, agents=ACTIVE_AGENTS)

        assert report.is_valid
        assert "router_without_default" in {issue.code for issue in report.warnings}


class TestStructure:
    def test_an_empty_graph_is_rejected(self) -> None:
        report = validate_definition(build([], []))

        assert codes(report) == {"empty_graph"}

    def test_duplicate_node_ids_are_rejected(self) -> None:
        definition = build(
            [node("start", "trigger"), node("start", "end")],
            [],
        )

        report = validate_definition(definition)

        assert "duplicate_node_id" in codes(report)

    def test_duplicate_edge_ids_are_rejected(self) -> None:
        definition = build(
            [node("start", "trigger"), node("done", "end"), node("other", "end")],
            [edge("e1", "start", "done"), edge("e1", "start", "other")],
        )

        report = validate_definition(definition)

        assert "duplicate_edge_id" in codes(report)

    def test_a_dangling_edge_is_rejected_and_names_the_edge(self) -> None:
        definition = build(
            [node("start", "trigger"), node("done", "end")],
            [edge("e1", "start", "done"), edge("e2", "done", "ghost")],
        )

        report = validate_definition(definition)

        issue = next(issue for issue in report.errors if issue.code == "dangling_edge")
        assert issue.edge_id == "e2"
        assert issue.details["missingNodeId"] == "ghost"

    def test_a_duplicate_connection_is_rejected(self) -> None:
        definition = build(
            [node("start", "trigger"), node("done", "end")],
            [edge("e1", "start", "done"), edge("e2", "start", "done")],
        )

        report = validate_definition(definition)

        assert "duplicate_edge" in codes(report)


class TestTrigger:
    def test_a_missing_trigger_is_rejected(self) -> None:
        definition = build(
            [node("only", "agent", agentId=AGENT_A), node("done", "end")],
            [edge("e1", "only", "done")],
        )

        report = validate_definition(definition, agents=ACTIVE_AGENTS)

        assert "missing_trigger" in codes(report)

    def test_two_triggers_are_rejected_and_both_are_named(self) -> None:
        definition = build(
            [node("a", "trigger"), node("b", "trigger"), node("done", "end")],
            [edge("e1", "a", "done"), edge("e2", "b", "done")],
        )

        report = validate_definition(definition)

        issues = [issue for issue in report.errors if issue.code == "multiple_triggers"]
        assert {issue.node_id for issue in issues} == {"a", "b"}

    def test_an_inbound_edge_into_the_trigger_is_rejected(self) -> None:
        definition = build(
            [node("start", "trigger"), node("mid", "agent", agentId=AGENT_A), node("done", "end")],
            [edge("e1", "start", "mid"), edge("e2", "mid", "start"), edge("e3", "mid", "done")],
        )

        report = validate_definition(definition, agents=ACTIVE_AGENTS)

        assert "trigger_has_inbound_edge" in codes(report)


class TestNodeConfiguration:
    def test_an_unknown_agent_is_rejected(self) -> None:
        report = validate_definition(linear(), agents=AgentLookup(set()))

        issue = next(issue for issue in report.errors if issue.code == "unknown_agent")
        assert issue.node_id in {"researcher", "writer"}

    def test_a_disabled_agent_is_rejected_separately(self) -> None:
        lookup = AgentLookup(active_ids={AGENT_A}, known_ids={AGENT_A, AGENT_B})

        report = validate_definition(linear(), agents=lookup)

        issue = next(issue for issue in report.errors if issue.code == "agent_not_active")
        assert issue.node_id == "writer"
        assert issue.details["agentId"] == AGENT_B

    def test_a_malformed_node_config_names_the_node(self) -> None:
        definition = build(
            [node("start", "trigger"), node("a", "agent"), node("done", "end")],
            [edge("e1", "start", "a"), edge("e2", "a", "done")],
        )

        report = validate_definition(definition, agents=ACTIVE_AGENTS)

        issue = next(issue for issue in report.errors if issue.code == "invalid_node_config")
        assert issue.node_id == "a"

    def test_a_static_telegram_output_requires_a_chat_id(self) -> None:
        definition = build(
            [
                node("start", "trigger"),
                node("send", "telegram_output", chatSource="static"),
                node("done", "end"),
            ],
            [edge("e1", "start", "send"), edge("e2", "send", "done")],
        )

        report = validate_definition(definition)

        assert "invalid_node_config" in codes(report)

    def test_an_end_node_may_not_have_outbound_edges(self) -> None:
        definition = build(
            [node("start", "trigger"), node("done", "end"), node("after", "end")],
            [edge("e1", "start", "done"), edge("e2", "done", "after")],
        )

        report = validate_definition(definition)

        assert "end_has_outbound_edge" in codes(report)

    def test_an_orphan_node_is_rejected(self) -> None:
        definition = build(
            [
                node("start", "trigger"),
                node("done", "end"),
                node("island", "agent", agentId=AGENT_A),
            ],
            [edge("e1", "start", "done")],
        )

        report = validate_definition(definition, agents=ACTIVE_AGENTS)

        assert "orphan_node" in codes(report)


class TestRouters:
    def test_a_router_needs_more_than_one_branch(self) -> None:
        definition = build(
            [node("start", "trigger"), node("pick", "router"), node("done", "end")],
            [edge("e1", "start", "pick"), edge("e2", "pick", "done", condition=APPROVE)],
        )

        report = validate_definition(definition)

        assert "router_needs_branches" in codes(report)

    def test_two_default_branches_are_rejected(self) -> None:
        definition = build(
            [
                node("start", "trigger"),
                node("pick", "router"),
                node("a", "end"),
                node("b", "end"),
            ],
            [
                edge("e1", "start", "pick"),
                edge("e2", "pick", "a", condition=APPROVE),
                edge("e3", "pick", "b", condition=APPROVE),
            ],
        )

        report = validate_definition(definition)

        assert "multiple_default_branches" in codes(report)

    def test_an_unconditional_router_branch_is_rejected_as_ambiguous(self) -> None:
        definition = build(
            [
                node("start", "trigger"),
                node("pick", "router"),
                node("a", "end"),
                node("b", "end"),
            ],
            [
                edge("e1", "start", "pick"),
                edge("e2", "pick", "a"),
                edge("e3", "pick", "b", condition=APPROVE),
            ],
        )

        report = validate_definition(definition)

        issue = next(issue for issue in report.errors if issue.code == "router_edge_unconditional")
        assert issue.edge_id == "e2"

    def test_otherwise_outside_a_router_is_rejected(self) -> None:
        definition = build(
            [node("start", "trigger"), node("a", "agent", agentId=AGENT_A), node("done", "end")],
            [edge("e1", "start", "a"), edge("e2", "a", "done", condition=APPROVE)],
        )

        report = validate_definition(definition, agents=ACTIVE_AGENTS)

        assert "otherwise_outside_router" in codes(report)


class TestMerges:
    def test_a_merge_needs_at_least_two_inbound_edges(self) -> None:
        definition = build(
            [
                node("start", "trigger"),
                node("a", "agent", agentId=AGENT_A),
                node("join", "merge"),
                node("done", "end"),
            ],
            [edge("e1", "start", "a"), edge("e2", "a", "join"), edge("e3", "join", "done")],
        )

        report = validate_definition(definition, agents=ACTIVE_AGENTS)

        assert "merge_needs_branches" in codes(report)

    def test_a_declared_source_must_actually_be_connected(self) -> None:
        definition = parallel_merge()
        merge = definition.node("join")
        assert merge is not None
        merge.config = {"sources": ["left", "right", "ghost"]}

        report = validate_definition(definition, agents=ACTIVE_AGENTS)

        issue = next(issue for issue in report.errors if issue.code == "merge_source_not_connected")
        assert issue.details["source"] == "ghost"


class TestReachabilityAndTermination:
    def test_an_unreachable_node_is_rejected(self) -> None:
        definition = build(
            [
                node("start", "trigger"),
                node("done", "end"),
                node("island", "agent", agentId=AGENT_A),
                node("island2", "end"),
            ],
            [edge("e1", "start", "done"), edge("e2", "island", "island2")],
        )

        report = validate_definition(definition, agents=ACTIVE_AGENTS)

        assert "unreachable_node" in codes(report)

    def test_a_graph_without_an_end_node_is_rejected(self) -> None:
        definition = build(
            [node("start", "trigger"), node("a", "agent", agentId=AGENT_A)],
            [edge("e1", "start", "a")],
        )

        report = validate_definition(definition, agents=ACTIVE_AGENTS)

        assert "missing_terminal_node" in codes(report)

    def test_a_branch_that_cannot_terminate_is_rejected(self) -> None:
        definition = build(
            [
                node("start", "trigger"),
                node("pick", "router"),
                node("done", "end"),
                node("deadend", "agent", agentId=AGENT_A),
            ],
            [
                edge("e1", "start", "pick"),
                edge("e2", "pick", "done", condition=APPROVE),
                edge("e3", "pick", "deadend", condition=REJECT),
            ],
        )

        report = validate_definition(definition, agents=ACTIVE_AGENTS)

        issue = next(issue for issue in report.errors if issue.code == "branch_cannot_terminate")
        assert issue.node_id == "deadend"


class TestLoops:
    def test_an_unbounded_cycle_is_rejected_and_names_the_feedback_edge(self) -> None:
        definition = rejection_loop()
        feedback = definition.edge("e4")
        assert feedback is not None
        feedback.loop = None

        report = validate_definition(definition, agents=ACTIVE_AGENTS)

        issue = next(issue for issue in report.errors if issue.code == "loop_without_bound")
        assert issue.edge_id == "e4"
        assert issue.details["nodes"] == ["researcher", "review", "writer"]

    def test_disagreeing_bounds_within_one_loop_are_rejected(self) -> None:
        definition = rejection_loop()
        second = definition.edge("e2")
        assert second is not None
        second.loop = {"maxIterations": 5}  # type: ignore[assignment]

        report = validate_definition(definition, agents=ACTIVE_AGENTS)

        assert "loop_bounds_disagree" in codes(report)

    def test_a_loop_with_no_exit_is_rejected(self) -> None:
        definition = build(
            [
                node("start", "trigger"),
                node("a", "agent", agentId=AGENT_A),
                node("b", "agent", agentId=AGENT_B),
                node("done", "end"),
            ],
            [
                edge("e1", "start", "a"),
                edge("e2", "a", "b"),
                edge("e3", "b", "a", condition=REJECT, loop={"maxIterations": 2}),
                edge("e4", "start", "done"),
            ],
        )

        report = validate_definition(definition, agents=ACTIVE_AGENTS)

        assert "loop_without_exit" in codes(report)

    def test_an_unconditional_feedback_edge_is_rejected(self) -> None:
        definition = rejection_loop()
        feedback = definition.edge("e4")
        assert feedback is not None
        feedback.condition = {"type": "always"}  # type: ignore[assignment]

        report = validate_definition(definition, agents=ACTIVE_AGENTS)

        issue = next(
            issue for issue in report.errors if issue.code == "loop_feedback_unconditional"
        )
        assert issue.edge_id == "e4"

    def test_the_platform_ceiling_is_enforced_by_the_model(self) -> None:
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            rejection_loop(max_iterations=11)

    def test_a_self_loop_is_detected_as_a_cycle(self) -> None:
        definition = build(
            [
                node("start", "trigger"),
                node("pick", "router"),
                node("done", "end"),
            ],
            [
                edge("e1", "start", "pick"),
                edge("e2", "pick", "pick", condition=REJECT),
                edge("e3", "pick", "done", condition=APPROVE),
            ],
        )

        report = validate_definition(definition)

        assert "loop_without_bound" in codes(report)


class TestLimits:
    def test_a_node_execution_limit_below_the_graph_size_is_rejected(self) -> None:
        definition = build(
            [
                node("start", "trigger"),
                node("a", "agent", agentId=AGENT_A),
                node("b", "agent", agentId=AGENT_B),
                node("done", "end"),
            ],
            [edge("e1", "start", "a"), edge("e2", "a", "b"), edge("e3", "b", "done")],
            maxNodeExecutions=2,
        )

        report = validate_definition(definition, agents=ACTIVE_AGENTS)

        assert "limit_below_graph_size" in codes(report)

    def test_a_very_short_deadline_is_only_a_warning(self) -> None:
        definition = build(
            [
                node("start", "trigger"),
                node("a", "agent", agentId=AGENT_A),
                node("done", "end"),
            ],
            [edge("e1", "start", "a"), edge("e2", "a", "done")],
            maxRunSeconds=15,
        )

        report = validate_definition(definition, agents=ACTIVE_AGENTS)

        assert report.is_valid
        assert "run_deadline_very_short" in {issue.code for issue in report.warnings}


class TestReportPayload:
    def test_issues_identify_nodes_and_edges_for_the_editor(self) -> None:
        definition = rejection_loop()
        feedback = definition.edge("e4")
        assert feedback is not None
        feedback.loop = None

        payload = validate_definition(definition, agents=ACTIVE_AGENTS).as_payload()

        assert payload["valid"] is False
        assert all(
            {"code", "message", "severity", "nodeId", "edgeId"} <= set(i) for i in payload["issues"]
        )


class TestGraphAnalysis:
    def test_the_loop_covers_the_whole_cycle(self) -> None:
        graph = analyse(rejection_loop())

        assert len(graph.loops) == 1
        loop = graph.loops[0]
        assert loop.nodes == frozenset({"researcher", "writer", "review"})
        assert loop.feedback_edge_ids == frozenset({"e4"})
        assert loop.exit_edge_ids == frozenset({"e5"})
        assert loop.max_iterations == 3

    def test_a_linear_graph_has_no_loops(self) -> None:
        assert analyse(linear()).loops == []

    def test_merges_do_not_wait_on_feedback_edges(self) -> None:
        """A merge inside a loop must not block on an iteration that has not happened."""
        definition = build(
            [
                node("start", "trigger"),
                node("join", "merge"),
                node("work", "agent", agentId=AGENT_A),
                node("pick", "router"),
                node("done", "end"),
            ],
            [
                edge("e1", "start", "join"),
                edge("e2", "join", "work"),
                edge("e3", "work", "pick"),
                edge("e4", "pick", "join", condition=REJECT, loop={"maxIterations": 2}),
                edge("e5", "pick", "done", condition=APPROVE),
            ],
        )
        graph = analyse(definition)

        assert graph.is_feedback("e4")
        assert [edge.id for edge in graph.join_edges("join")] == ["e1"]

    def test_all_inbound_edges_of_a_plain_merge_are_join_edges(self) -> None:
        graph = analyse(parallel_merge())

        assert {edge.id for edge in graph.join_edges("join")} == {"e3", "e4"}

    def test_iteration_scope_is_the_loop_key_for_loop_members(self) -> None:
        graph = analyse(rejection_loop())

        assert graph.iteration_scope("researcher") == graph.loops[0].key
        assert graph.iteration_scope("done") == ""

    def test_analysis_is_stable_across_repeated_calls(self) -> None:
        first = analyse(rejection_loop())
        second = analyse(rejection_loop())

        assert [loop.key for loop in first.loops] == [loop.key for loop in second.loops]
        assert first.feedback_edge_ids == second.feedback_edge_ids
