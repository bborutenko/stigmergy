"""Shared fixtures for the stigmergy test suite.

Everything here is offline: no fixture touches an LLM provider, reads an API key,
or imports ``main``. The builder tests use ``FakeNodeFactory``; the sandbox tests
run the real launcher in a child interpreter.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from contracts import NodeBudget, Plan, Task
from workflow import END, Workflow


class _CollectingHandler(logging.Handler):
    """A handler that keeps every record, for tests that cannot use caplog.

    The application logger disables propagation, so ``caplog`` (which hangs off
    the root logger) never sees these records; the tests attach this handler to
    the specific ``stigmergy`` logger instead.
    """

    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def capture_logs() -> Callable[..., Any]:
    """Capture records emitted on one named logger for the duration of a ``with``.

    Usage::

        with capture_logs("stigmergy.graph.static") as records:
            ...

    The handler is added to that logger only and removed afterwards; the
    logger's original level is restored, so no state leaks between tests.
    """

    @contextmanager
    def _capture(
        name: str, level: int = logging.DEBUG
    ) -> Iterator[list[logging.LogRecord]]:
        logger = logging.getLogger(name)
        handler = _CollectingHandler()
        previous_level = logger.level
        logger.addHandler(handler)
        logger.setLevel(level)
        try:
            yield handler.records
        finally:
            logger.removeHandler(handler)
            logger.setLevel(previous_level)

    return _capture


def _task(task_id: str) -> Task:
    return Task(
        id=task_id,
        description=f"Complete task {task_id}.",
        relevant_files=[f"src/{task_id}.py"],
        tools=["read_file", "write_file"],
    )


@pytest.fixture
def make_plan() -> Callable[..., Plan]:
    """Build a valid ``Plan`` with ``n`` tasks in declaration order."""

    def _make(n: int = 2) -> Plan:
        ids = [str(i) for i in range(1, n + 1)]
        return Plan(
            description="Do the whole job.",
            tasks=[_task(task_id) for task_id in ids],
            sequence=list(ids),
        )

    return _make


@pytest.fixture
def sample_plan(make_plan: Callable[..., Plan]) -> Plan:
    """A small valid plan: tasks "1" and "2", executed in that order."""
    return make_plan(2)


@pytest.fixture
def node_budget() -> Callable[..., NodeBudget]:
    """A ``NodeBudget`` helper with sane defaults."""

    def _budget(
        *,
        max_steps: int = 10,
        max_input_tokens: int = 40_000,
        max_output_tokens: int = 4_000,
    ) -> NodeBudget:
        return NodeBudget(
            max_steps=max_steps,
            max_input_tokens=max_input_tokens,
            max_output_tokens=max_output_tokens,
        )

    return _budget


@pytest.fixture
def build_manifest(
    node_budget: Callable[..., NodeBudget],
) -> Callable[..., Any]:
    """Compile a valid manifest through the public ``Workflow`` API.

    ``nodes`` is a list of dicts: ``id``, ``task_id`` and optional
    ``instructions``/``skills``/``budget``. ``routes`` maps a src node id to a
    dict with ``targets`` (node ids or ``END``), and optional
    ``max_iterations``/``on_exhausted``.
    """

    def _build(
        plan: Plan,
        nodes: list[dict[str, Any]],
        routes: dict[str, dict[str, Any]],
        entry: str,
    ) -> Any:
        workflow = Workflow(plan)
        refs = {}
        for spec in nodes:
            kwargs: dict[str, Any] = {}
            if "output_schema" in spec:
                kwargs["output_schema"] = spec["output_schema"]
            refs[spec["id"]] = workflow.node(
                spec["id"],
                task_id=spec["task_id"],
                instructions=spec.get("instructions", f"Execute {spec['id']}."),
                skills=spec.get("skills", ("read_file",)),
                budget=spec.get("budget", node_budget()),
                **kwargs,
            )
        workflow.entry(refs[entry])
        for src, route in routes.items():
            targets = [
                END if target == END else refs[target] for target in route["targets"]
            ]
            on_exhausted = route.get("on_exhausted", END)
            fallback = END if on_exhausted == END else refs[on_exhausted]
            workflow.route(
                refs[src],
                targets,
                max_iterations=route.get("max_iterations", 1),
                on_exhausted=fallback,
            )
        return workflow.build()

    return _build


@pytest.fixture
def make_result() -> Callable[..., dict[str, Any]]:
    """A structured ``NodeResult``-shaped dict."""

    def _result(
        next_node: str,
        *,
        summary: str = "did the work",
        reason: str = "it is the next step",
        problem: str | None = None,
    ) -> dict[str, Any]:
        return {
            "summary": summary,
            "next_node": next_node,
            "reason": reason,
            "problem": problem,
        }

    return _result
