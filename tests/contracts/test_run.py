"""RunReport: the shape one dynamic-graph run reports back."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from contracts import RunReport


def test_run_report_defaults_trace_and_outputs_to_empty() -> None:
    report = RunReport(
        run_id="run-1",
        attempt=1,
        outcome="completed",
        summary="the run completed",
    )

    assert report.trace == []
    assert report.node_outputs == {}


def test_run_report_default_containers_are_independent() -> None:
    first = RunReport(run_id="a", attempt=1, outcome="completed", summary="s")
    second = RunReport(run_id="b", attempt=1, outcome="completed", summary="s")

    first.trace.append("x")
    first.node_outputs["x"] = {"summary": "s"}

    assert second.trace == []
    assert second.node_outputs == {}


def test_run_report_accepts_both_outcomes() -> None:
    for outcome in ("completed", "failed"):
        report = RunReport(
            run_id="r", attempt=1, outcome=outcome, summary="s"
        )
        assert report.outcome == outcome


@pytest.mark.parametrize("attempt", [0, -1])
def test_run_report_rejects_a_non_positive_attempt(attempt: int) -> None:
    with pytest.raises(ValidationError):
        RunReport(
            run_id="r", attempt=attempt, outcome="completed", summary="s"
        )


@pytest.mark.parametrize("outcome", ["done", "error", "COMPLETED", ""])
def test_run_report_rejects_an_unknown_outcome(outcome: str) -> None:
    with pytest.raises(ValidationError):
        RunReport(run_id="r", attempt=1, outcome=outcome, summary="s")  # type: ignore[arg-type]


def test_run_report_round_trips_node_outputs() -> None:
    report = RunReport(
        run_id="r",
        attempt=2,
        outcome="completed",
        summary="s",
        trace=["a", "b"],
        node_outputs={"a": {"summary": "did a", "next_node": "b"}},
    )

    restored = RunReport.model_validate_json(report.model_dump_json())

    assert restored == report
