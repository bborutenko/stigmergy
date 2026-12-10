"""Logging at the static graph's phase boundaries and routing decisions.

These are focused node-level tests: the existing ``test_static.py`` already pins
the end-to-end behaviour, so this file only adds the log contract — one record at
the right level with the run context, no duplicate tracebacks, and routing lines
that name the destination.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

import pytest
from langgraph.errors import GraphBubbleUp

from contracts import Plan
from graph import static as static_module
from graph.static import (
    BuildNode,
    ExecuteNode,
    JudgeNode,
    PlanNode,
    _retry_or_end,
    _route_after_judge,
    _route_after_node,
)
from langgraph.graph import END
from storage import ArtifactStore

LOG = "stigmergy.graph.static"


class _Raising:
    """A callable that raises the given exception exactly as a collaborator would."""

    def __init__(self, error: BaseException) -> None:
        self._error = error

    def __call__(self, *, session: Any) -> Any:
        raise self._error

    def invoke(self, *args: Any, **kwargs: Any) -> Any:
        raise self._error


class _RaisingNodeFactory:
    def __call__(self, node: Any):
        def invoke(prompt: str) -> dict[str, Any]:
            raise RuntimeError("the node agent exploded")

        return invoke


def _error_records(records: list[logging.LogRecord]) -> list[logging.LogRecord]:
    return [record for record in records if record.levelno >= logging.ERROR]


# ----- one exception log per generic phase failure -----


def test_plan_node_logs_one_exception_with_the_run_context(capture_logs) -> None:
    node = PlanNode(SimpleNamespace(planner=_Raising(RuntimeError("planner exploded"))))

    with capture_logs(LOG) as records:
        result = node({"goal": "g", "attempt": 2, "run_id": "run-x"})

    assert result == {"error": "planning failed: RuntimeError: planner exploded"}
    (record,) = records
    assert record.levelno == logging.ERROR
    assert record.getMessage() == "plan phase failed"
    assert record.exc_info is not None
    assert (record.run_id, record.attempt) == ("run-x", 2)


def test_build_node_logs_one_exception_with_the_run_context(
    tmp_path, sample_plan: Plan, capture_logs
) -> None:
    deps = SimpleNamespace(
        builder=_Raising(RuntimeError("builder exploded")),
        store=ArtifactStore(tmp_path / "runs"),
    )
    node = BuildNode(deps)
    state = {
        "attempt": 2,
        "run_id": "run-x",
        "plan": sample_plan.model_dump(mode="json"),
    }

    with capture_logs(LOG) as records:
        result = node(state)

    assert result["error"].startswith(
        "building failed: RuntimeError: builder exploded"
    )
    (record,) = records
    assert record.levelno == logging.ERROR
    assert record.getMessage() == "build phase failed"
    assert record.exc_info is not None
    assert (record.run_id, record.attempt) == ("run-x", 2)


def test_judge_node_logs_one_exception_with_the_run_context(
    tmp_path, sample_plan: Plan, capture_logs
) -> None:
    deps = SimpleNamespace(
        judger=_Raising(RuntimeError("judger exploded")),
        store=ArtifactStore(tmp_path / "runs"),
    )
    node = JudgeNode(deps)
    state = {
        "attempt": 2,
        "run_id": "run-x",
        "plan": sample_plan.model_dump(mode="json"),
    }

    with capture_logs(LOG) as records:
        result = node(state)

    assert result == {"error": "judging failed: RuntimeError: judger exploded"}
    (record,) = records
    assert record.levelno == logging.ERROR
    assert record.getMessage() == "judge phase failed"
    assert record.exc_info is not None
    assert (record.run_id, record.attempt) == ("run-x", 2)


# ----- an interrupt is a pause, never an exception log -----


def test_plan_node_rethrows_graph_bubble_up_without_logging(capture_logs) -> None:
    node = PlanNode(SimpleNamespace(planner=_Raising(GraphBubbleUp())))

    with capture_logs(LOG) as records:
        with pytest.raises(GraphBubbleUp):
            node({"goal": "g", "attempt": 1, "run_id": "run-x"})

    assert records == []


def test_build_node_rethrows_graph_bubble_up_without_logging(
    tmp_path, sample_plan: Plan, capture_logs
) -> None:
    deps = SimpleNamespace(
        builder=_Raising(GraphBubbleUp()),
        store=ArtifactStore(tmp_path / "runs"),
    )
    node = BuildNode(deps)
    state = {
        "attempt": 1,
        "run_id": "run-x",
        "plan": sample_plan.model_dump(mode="json"),
    }

    with capture_logs(LOG) as records:
        with pytest.raises(GraphBubbleUp):
            node(state)

    assert records == []


def test_judge_node_rethrows_graph_bubble_up_without_logging(
    tmp_path, sample_plan: Plan, capture_logs
) -> None:
    deps = SimpleNamespace(
        judger=_Raising(GraphBubbleUp()),
        store=ArtifactStore(tmp_path / "runs"),
    )
    node = JudgeNode(deps)
    state = {
        "attempt": 1,
        "run_id": "run-x",
        "plan": sample_plan.model_dump(mode="json"),
    }

    with capture_logs(LOG) as records:
        with pytest.raises(GraphBubbleUp):
            node(state)

    assert records == []


# ----- execute delegates the traceback to run_graph -----


def test_execute_node_does_not_repeat_the_run_graph_traceback(
    tmp_path, sample_plan: Plan, build_manifest, capture_logs
) -> None:
    manifest = build_manifest(
        sample_plan,
        [{"id": "a", "task_id": "1"}, {"id": "b", "task_id": "2"}],
        {"a": {"targets": ["b"]}, "b": {"targets": ["END"]}},
        entry="a",
    )
    deps = SimpleNamespace(
        node_factory=_RaisingNodeFactory(),
        store=ArtifactStore(tmp_path / "runs"),
        recursion_limit=10,
    )
    node = ExecuteNode(deps)
    state = {
        "attempt": 1,
        "run_id": "run-x",
        "plan": sample_plan.model_dump(mode="json"),
        "manifest": manifest.model_dump(mode="json"),
    }

    with (
        capture_logs(LOG) as static_records,
        capture_logs("stigmergy.builder.run") as run_records,
    ):
        result = node(state)

    assert result["report"]["outcome"] == "failed"
    # run_graph owns the one traceback for a node failure; execute adds none.
    exceptions = [record for record in run_records if record.exc_info is not None]
    assert len(exceptions) == 1
    assert exceptions[0].getMessage() == "dynamic run node failure"
    assert _error_records(static_records) == []


# ----- routing lines -----


def test_a_successful_route_logs_one_info_naming_the_next_node(capture_logs) -> None:
    state = {"run_id": "run-x", "attempt": 1}

    with capture_logs(LOG) as records:
        assert _route_after_node(state, max_attempts=3) == "build"

    (record,) = records
    assert record.levelno == logging.INFO
    assert record.getMessage() == "routing to build"
    assert (record.run_id, record.attempt) == ("run-x", 1)


def test_a_failed_route_logs_exactly_one_retry(capture_logs) -> None:
    state = {"run_id": "run-x", "attempt": 1, "error": "boom"}

    with capture_logs(LOG) as records:
        assert _route_after_node(state, max_attempts=2) == "retry"

    (record,) = records
    assert record.getMessage() == "routing to retry"


def test_a_failed_route_at_the_budget_logs_exactly_one_end(capture_logs) -> None:
    state = {"run_id": "run-x", "attempt": 2, "error": "boom"}

    with capture_logs(LOG) as records:
        assert _route_after_node(state, max_attempts=2) == END

    (record,) = records
    assert record.getMessage() == "routing to END"


def test_a_passing_verdict_route_logs_one_end(capture_logs) -> None:
    state = {"run_id": "run-x", "attempt": 1, "verdict": {"passed": True}}

    with capture_logs(LOG) as records:
        assert _route_after_judge(state, max_attempts=2) == END

    (record,) = records
    assert record.getMessage() == "routing to END"


def test_a_failing_verdict_at_the_budget_logs_one_end(capture_logs) -> None:
    state = {"run_id": "run-x", "attempt": 2, "verdict": {"passed": False}}

    with capture_logs(LOG) as records:
        assert _route_after_judge(state, max_attempts=2) == END

    (record,) = records
    assert record.getMessage() == "routing to END"


def test_retry_or_end_logs_exactly_one_line(capture_logs) -> None:
    with capture_logs(LOG) as records:
        assert _retry_or_end({"run_id": "run-x", "attempt": 1}, 2) == "retry"

    assert [record.getMessage() for record in records] == ["routing to retry"]


def test_a_route_with_attempt_but_no_run_id_logs_a_dash_instead_of_raising(
    capture_logs,
) -> None:
    # Outside a graph there is no config to supply a thread id, and this state has
    # no run_id: the routing line must still be emitted with the placeholder.
    state = {"attempt": 1}

    with capture_logs(LOG) as records:
        assert _route_after_node(state, max_attempts=3) == "build"

    (record,) = records
    assert (record.run_id, record.attempt) == ("-", 1)


def test_a_route_missing_state_run_id_uses_the_configured_thread_id(
    monkeypatch: pytest.MonkeyPatch, capture_logs
) -> None:
    monkeypatch.setattr(
        static_module,
        "get_config",
        lambda: {"configurable": {"thread_id": "thread-9"}},
    )

    with capture_logs(LOG) as records:
        assert _route_after_node({"attempt": 2}, max_attempts=3) == "build"

    (record,) = records
    assert (record.run_id, record.attempt) == ("thread-9", 2)
