from __future__ import annotations

from yuno.domain.summaries import ELISION, dropped_count, fold


class TestFold:
    def test_nothing_to_fold_leaves_the_summary_alone(self) -> None:
        result = fold("existing summary", [], max_chars=200)

        assert result.summary == "existing summary"
        assert result.folded == 0

    def test_blank_entries_are_not_folded(self) -> None:
        result = fold("", ["   ", "", "\n"], max_chars=200)

        assert result.folded == 0
        assert result.summary == ""

    def test_a_first_fold_keeps_the_entries_verbatim(self) -> None:
        result = fold("", ["user: hello", "agent: hi"], max_chars=200)

        assert result.folded == 2
        assert result.summary == "user: hello\nagent: hi"
        assert dropped_count(result.summary) == 0

    def test_a_second_fold_carries_the_first_forward(self) -> None:
        first = fold("", ["one", "two"], max_chars=200)

        second = fold(first.summary, ["three"], max_chars=200)

        assert second.summary.splitlines() == ["one", "two", "three"]

    def test_the_oldest_lines_are_dropped_when_the_budget_runs_out(self) -> None:
        # Newest content is what the next turn is most likely to need.
        result = fold("", [f"entry {index}" for index in range(20)], max_chars=60)

        assert "entry 19" in result.summary
        assert "entry 0" not in result.summary

    def test_dropped_lines_are_counted_rather_than_silently_lost(self) -> None:
        result = fold("", [f"entry {index}" for index in range(20)], max_chars=60)

        assert dropped_count(result.summary) > 0
        assert "folded into this summary" in result.summary

    def test_the_fold_marker_is_not_carried_forward_as_content(self) -> None:
        first = fold("", [f"entry {index}" for index in range(20)], max_chars=60)

        second = fold(first.summary, ["newest"], max_chars=60)

        # Exactly one marker line, not one per pass.
        markers = [line for line in second.summary.splitlines() if line.startswith("[")]
        assert len(markers) == 1

    def test_one_enormous_entry_cannot_consume_the_whole_budget(self) -> None:
        result = fold("", ["x" * 5_000, "the newest thing"], max_chars=200)

        assert "the newest thing" in result.summary
        assert ELISION in result.summary
        assert len(result.summary) <= 200 + len(ELISION) * 2

    def test_the_summary_stays_within_its_budget_across_many_folds(self) -> None:
        summary = ""
        for round_index in range(30):
            summary = fold(summary, [f"round {round_index} entry"], max_chars=150).summary

        # The whole point: a thread that never stops does not grow forever.
        assert len(summary) <= 200

    def test_the_marker_reads_correctly_for_one_dropped_entry(self) -> None:
        # Budget fits two of the three, so exactly one is folded away.
        result = fold("", ["aaa", "bbb", "ccc"], max_chars=9)

        assert dropped_count(result.summary) == 1
        assert "1 earlier entry folded into this summary" in result.summary

    def test_the_marker_reads_correctly_for_several_dropped_entries(self) -> None:
        result = fold("", ["aaa", "bbb", "ccc", "ddd"], max_chars=9)

        assert dropped_count(result.summary) == 2
        assert "2 earlier entries folded into this summary" in result.summary

    def test_dropped_count_of_a_summary_with_no_marker_is_zero(self) -> None:
        assert dropped_count("just some content\nand more") == 0

    def test_dropped_count_ignores_an_unrelated_bracketed_line(self) -> None:
        assert dropped_count("[not a marker]\ncontent") == 0
