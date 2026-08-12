from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from yuno.domain.workflow import (
    AlwaysCondition,
    ExpressionCondition,
    OtherwiseCondition,
    evaluate_condition,
    resolve_path,
)

CONTEXT: dict[str, Any] = {
    "output": {
        "text": "The draft needs another pass.",
        "data": {"decision": "reject", "score": 42, "flags": ["stale", "thin"]},
    },
    "input": {"input": "Explain durable queues"},
    "nodes": {"researcher": {"text": "Facts."}},
}


class TestResolvePath:
    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            ("$.output.data.decision", "reject"),
            ("$.output.data.score", 42),
            ("$.output.data.flags[0]", "stale"),
            ("$.output.data.flags[1]", "thin"),
            ("$.nodes.researcher.text", "Facts."),
            ("$", CONTEXT),
        ],
    )
    def test_resolves_known_paths(self, path: str, expected: Any) -> None:
        found, value = resolve_path(path, CONTEXT)

        assert found is True
        assert value == expected

    @pytest.mark.parametrize(
        "path",
        [
            "$.output.missing",
            "$.output.data.flags[9]",
            "$.output.text.nested",
            "$.nodes.writer.text",
        ],
    )
    def test_missing_paths_do_not_raise(self, path: str) -> None:
        """A router must never crash on unexpected agent output."""
        found, value = resolve_path(path, CONTEXT)

        assert found is False
        assert value is None


class TestEvaluateCondition:
    def test_always_matches(self) -> None:
        assert evaluate_condition(AlwaysCondition(), CONTEXT) is True

    def test_otherwise_never_matches_directly(self) -> None:
        """The router resolves the default branch after seeing no sibling matched."""
        assert evaluate_condition(OtherwiseCondition(), CONTEXT) is False

    @pytest.mark.parametrize(
        ("operator", "value", "path", "expected"),
        [
            ("eq", "reject", "$.output.data.decision", True),
            ("eq", "REJECT", "$.output.data.decision", True),
            ("eq", "approve", "$.output.data.decision", False),
            ("ne", "approve", "$.output.data.decision", True),
            ("gt", 40, "$.output.data.score", True),
            ("gt", 42, "$.output.data.score", False),
            ("gte", 42, "$.output.data.score", True),
            ("lt", 50, "$.output.data.score", True),
            ("lte", 42, "$.output.data.score", True),
            ("contains", "another pass", "$.output.text", True),
            ("contains", "stale", "$.output.data.flags", True),
            ("not_contains", "shipped", "$.output.text", True),
            ("matches", r"needs \w+ pass", "$.output.text", True),
            ("matches", r"^approved", "$.output.text", False),
            ("exists", None, "$.output.data.decision", True),
            ("exists", None, "$.output.data.absent", False),
            ("not_exists", None, "$.output.data.absent", True),
        ],
    )
    def test_operators(self, operator: str, value: Any, path: str, expected: bool) -> None:
        condition = ExpressionCondition(path=path, operator=operator, value=value)

        assert evaluate_condition(condition, CONTEXT) is expected

    def test_a_missing_path_never_matches_a_comparison(self) -> None:
        condition = ExpressionCondition(path="$.output.data.absent", operator="eq", value="x")

        assert evaluate_condition(condition, CONTEXT) is False

    def test_numeric_comparison_against_a_string_is_false_not_an_error(self) -> None:
        condition = ExpressionCondition(path="$.output.text", operator="gt", value=1)

        assert evaluate_condition(condition, CONTEXT) is False

    def test_evaluation_is_deterministic(self) -> None:
        condition = ExpressionCondition(
            path="$.output.data.decision", operator="eq", value="reject"
        )

        assert {evaluate_condition(condition, CONTEXT) for _ in range(20)} == {True}


class TestConditionValidation:
    def test_rejects_a_path_that_does_not_start_at_root(self) -> None:
        with pytest.raises(ValidationError, match=r"must start with"):
            ExpressionCondition(path="output.decision")

    def test_rejects_an_empty_path_segment(self) -> None:
        with pytest.raises(ValidationError, match="empty path segment"):
            ExpressionCondition(path="$.output..decision")

    def test_rejects_an_invalid_regular_expression(self) -> None:
        with pytest.raises(ValidationError, match="valid regular expression"):
            ExpressionCondition(path="$.output.text", operator="matches", value="(unclosed")

    def test_rejects_a_non_string_pattern(self) -> None:
        with pytest.raises(ValidationError, match="string pattern"):
            ExpressionCondition(path="$.output.text", operator="matches", value=7)

    def test_rejects_a_non_numeric_comparison_value(self) -> None:
        with pytest.raises(ValidationError, match="numeric value"):
            ExpressionCondition(path="$.output.data.score", operator="gt", value="high")

    def test_rejects_a_value_on_an_existence_operator(self) -> None:
        with pytest.raises(ValidationError, match="takes no value"):
            ExpressionCondition(path="$.a", operator="exists", value="x")

    def test_rejects_an_unknown_operator(self) -> None:
        with pytest.raises(ValidationError):
            ExpressionCondition(path="$.a", operator="approximately")
