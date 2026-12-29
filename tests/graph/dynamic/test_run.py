"""run_graph: every ending becomes a RunReport, never an exception."""

from __future__ import annotations

from typing import Any

from graph.dynamic import FakeNodeFactory, run_graph
from graph.dynamic.nodes import NodeCallable


def _chain(build_manifest, plan):
    """A valid two-node graph ``a -> b -> END`` over the plan's two tasks."""
    return build_manifest(
        plan,
        [{"id": "a", "task_id": "1"}, {"id": "b", "task_id": "2"}],
        {"a": {"targets": ["b"]}, "b": {"targets": ["END"]}},
        entry="a",
    )


def _loop(build_manifest, plan):
    """A valid graph whose ``b -> a`` back edge may repeat many times."""
    return build_manifest(
        plan,
        [{"id": "a", "task_id": "1"}, {"id": "b", "task_id": "2"}],
        {
            "a": {"targets": ["b"]},
            "b": {"targets": ["a", "END"], "max_iterations": 100, "on_exhausted": "END"},
        },
        entry="a",
    )


class _RaisingFactory:
    """A factory whose every node raises when invoked."""

    def __call__(self, node) -> NodeCallable:
        def invoke(prompt: str) -> dict[str, Any]:
            raise RuntimeError("the node agent exploded")

        return invoke


def test_completed_run_reports_trace_outputs_and_summary(
    build_manifest, sample_plan, make_result
) -> None:
    manifest = _chain(build_manifest, sample_plan)
    factory = FakeNodeFactory(
        {
            "a": [make_result("b", summary="did a")],
            "b": [make_result("END", summary="did b")],
        }
    )

    report = run_graph(
        manifest,
        sample_plan,
        run_id="run-1",
        attempt=1,
        factory=factory,
        recursion_limit=10,
    )

    assert report.run_id == "run-1"
    assert report.attempt == 1
    assert report.outcome == "completed"
    assert report.trace == ["a", "b"]
    assert set(report.node_outputs) == {"a", "b"}
    assert report.node_outputs["a"]["summary"] == "did a"
    assert report.summary == "the run completed after 2 node(s): a, b"


def test_illegal_next_node_becomes_a_failed_report_not_a_raise(
    build_manifest, sample_plan, make_result
) -> None:
    manifest = _chain(build_manifest, sample_plan)
    factory = FakeNodeFactory({"a": [make_result("nowhere")]})

    report = run_graph(
        manifest,
        sample_plan,
        run_id="run-1",
        attempt=1,
        factory=factory,
        recursion_limit=10,
    )

    assert report.outcome == "failed"
    assert "routing error" in report.summary
    assert "nowhere" in report.summary
    assert report.trace == []
    assert report.node_outputs == {}


def test_spent_recursion_limit_becomes_a_failed_report(
    build_manifest, sample_plan, make_result
) -> None:
    manifest = _loop(build_manifest, sample_plan)
    factory = FakeNodeFactory(
        {"a": [make_result("b")], "b": [make_result("a")]}
    )

    report = run_graph(
        manifest,
        sample_plan,
        run_id="run-1",
        attempt=1,
        factory=factory,
        recursion_limit=5,
    )

    assert report.outcome == "failed"
    assert "exceeded 5 steps" in report.summary
    assert report.trace == []
    assert report.node_outputs == {}


def test_a_node_exception_becomes_a_failed_report(
    build_manifest, sample_plan
) -> None:
    manifest = _chain(build_manifest, sample_plan)

    report = run_graph(
        manifest,
        sample_plan,
        run_id="run-1",
        attempt=1,
        factory=_RaisingFactory(),
        recursion_limit=10,
    )

    assert report.outcome == "failed"
    assert "node failure: RuntimeError: the node agent exploded" in report.summary
    assert report.trace == []
    assert report.node_outputs == {}


def test_run_graph_reports_the_attempt_it_was_given(
    build_manifest, sample_plan, make_result
) -> None:
    manifest = _chain(build_manifest, sample_plan)
    factory = FakeNodeFactory(
        {"a": [make_result("b")], "b": [make_result("END")]}
    )

    report = run_graph(
        manifest,
        sample_plan,
        run_id="run-9",
        attempt=3,
        factory=factory,
        recursion_limit=10,
    )

    assert (report.run_id, report.attempt) == ("run-9", 3)
