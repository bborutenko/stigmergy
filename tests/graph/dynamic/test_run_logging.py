"""run_graph's log contract: one line per outcome, no second traceback.

The behavioural outcomes are already pinned by ``test_run.py``; these tests only
add what each branch writes to the log, and that an expected failure is logged
without a traceback while an unexpected one carries exactly one.
"""

from __future__ import annotations

import logging
from typing import Any

from graph.dynamic import FakeNodeFactory, run_graph
from graph.dynamic.nodes import NodeCallable

LOG = "stigmergy.graph.dynamic.run"


class _RaisingFactory:
    def __call__(self, node: Any) -> NodeCallable:
        def invoke(prompt: str) -> dict[str, Any]:
            raise RuntimeError("the node agent exploded")

        return invoke


def _chain(build_manifest, plan):
    return build_manifest(
        plan,
        [{"id": "a", "task_id": "1"}, {"id": "b", "task_id": "2"}],
        {"a": {"targets": ["b"]}, "b": {"targets": ["END"]}},
        entry="a",
    )


def _loop(build_manifest, plan):
    return build_manifest(
        plan,
        [{"id": "a", "task_id": "1"}, {"id": "b", "task_id": "2"}],
        {
            "a": {"targets": ["b"]},
            "b": {"targets": ["a", "END"], "max_iterations": 100, "on_exhausted": "END"},
        },
        entry="a",
    )


def _errors(records: list[logging.LogRecord]) -> list[logging.LogRecord]:
    return [record for record in records if record.levelno >= logging.ERROR]


def test_a_completed_run_logs_start_and_finish_at_info(
    build_manifest, sample_plan, make_result, capture_logs
) -> None:
    manifest = _chain(build_manifest, sample_plan)
    factory = FakeNodeFactory(
        {
            "a": [make_result("b", summary="did a")],
            "b": [make_result("END", summary="did b")],
        }
    )

    with capture_logs(LOG) as records:
        report = run_graph(
            manifest,
            sample_plan,
            run_id="run-1",
            attempt=2,
            factory=factory,
            recursion_limit=10,
        )

    assert report.outcome == "completed"
    assert [record.levelno for record in records] == [logging.INFO, logging.INFO]
    assert records[0].getMessage() == "dynamic run started"
    assert records[-1].getMessage() == "dynamic run completed after 2 node(s)"
    assert [(record.run_id, record.attempt) for record in records] == [
        ("run-1", 2),
        ("run-1", 2),
    ]


def test_a_routing_error_logs_one_error_without_a_traceback(
    build_manifest, sample_plan, make_result, capture_logs
) -> None:
    manifest = _chain(build_manifest, sample_plan)
    factory = FakeNodeFactory({"a": [make_result("nowhere")]})

    with capture_logs(LOG) as records:
        report = run_graph(
            manifest,
            sample_plan,
            run_id="run-1",
            attempt=1,
            factory=factory,
            recursion_limit=10,
        )

    assert report.outcome == "failed"
    (error,) = _errors(records)
    assert error.getMessage().startswith("dynamic run routing error:")
    # ``exc_info=False`` is recorded as False, which means "no traceback".
    assert not error.exc_info
    assert error.exc_text is None


def test_a_spent_recursion_limit_logs_one_error_without_a_traceback(
    build_manifest, sample_plan, make_result, capture_logs
) -> None:
    manifest = _loop(build_manifest, sample_plan)
    factory = FakeNodeFactory({"a": [make_result("b")], "b": [make_result("a")]})

    with capture_logs(LOG) as records:
        report = run_graph(
            manifest,
            sample_plan,
            run_id="run-1",
            attempt=1,
            factory=factory,
            recursion_limit=5,
        )

    assert report.outcome == "failed"
    (error,) = _errors(records)
    assert error.getMessage().startswith("dynamic run exceeded 5 steps:")
    assert not error.exc_info
    assert error.exc_text is None


def test_a_node_exception_logs_exactly_one_traceback(
    build_manifest, sample_plan, capture_logs
) -> None:
    manifest = _chain(build_manifest, sample_plan)

    with capture_logs(LOG) as records:
        report = run_graph(
            manifest,
            sample_plan,
            run_id="run-1",
            attempt=1,
            factory=_RaisingFactory(),
            recursion_limit=10,
        )

    assert report.outcome == "failed"
    assert report.summary == (
        "node failure: RuntimeError: the node agent exploded"
    )
    (error,) = _errors(records)
    assert error.getMessage() == "dynamic run node failure"
    assert error.exc_info is not None
    # The start line carries the same run context as the failure.
    assert (error.run_id, error.attempt) == ("run-1", 1)
