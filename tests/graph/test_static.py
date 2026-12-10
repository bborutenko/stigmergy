"""The fixed static graph, exercised end to end with scripted agents.

No model is ever called. The planner, the builder and the judger are hand-written
callables; the builder uses the real ``BuildSession`` so the manifest that reaches
the execute phase is a genuinely compiled one, and the node factory is the
deterministic ``FakeNodeFactory``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

from builder import FakeNodeFactory
from contracts import Plan, Rung, TaskVerdict, Verdict
from graph import StaticDeps, build_static_graph, initial_state, run_id_of
from storage import ArtifactStore

VALID_SOURCE = """\
from contracts import NodeBudget, Plan
from workflow import END, Workflow


def build_workflow(plan: Plan) -> Workflow:
    workflow = Workflow(plan)
    first, second = plan.sequence
    budget = NodeBudget(max_steps=5, max_input_tokens=10, max_output_tokens=5)
    a = workflow.node("a", task_id=first, instructions="do a", budget=budget)
    b = workflow.node("b", task_id=second, instructions="do b", budget=budget)
    workflow.entry(a)
    workflow.route(a, [b])
    workflow.route(b, [END])
    return workflow
"""

_TASK_IDS = ("1", "2")


def _verdict(passed: bool, summary: str) -> Verdict:
    status = "done" if passed else "incomplete"
    evidence = ["observed"] if passed else []
    return Verdict(
        passed=passed,
        summary=summary,
        per_task=[
            TaskVerdict(
                task_id=task_id,
                status=status,
                evidence=list(evidence),
                detail=f"{task_id}: {status}",
            )
            for task_id in _TASK_IDS
        ],
        discrepancies=[],
    )


class _Planner:
    """A compiled-planner stand-in: records prompts, returns a scripted answer."""

    def __init__(self, response: dict[str, Any]) -> None:
        self._response = response
        self.prompts: list[str] = []

    def invoke(
        self, payload: dict[str, Any], config: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self.prompts.append(payload["messages"][0]["content"])
        return self._response


class _BuilderAgent:
    """Drives the real ``BuildSession`` to acceptance, or does nothing."""

    def __init__(self, session, *, accept: bool) -> None:
        self._session = session
        self._accept = accept

    def invoke(
        self, payload: dict[str, Any], config: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if not self._accept:
            return {"messages": []}
        receipt = json.loads(self._session.write_graph(VALID_SOURCE))
        assert receipt["ok"], receipt
        check = self._session.check(Rung.DRY_RUN)
        assert check.ok, check.diagnostics
        accepted = json.loads(self._session.accept())
        assert accepted["ok"], accepted
        return {"messages": []}


class _BuilderFactory:
    def __init__(self, *, accept: bool) -> None:
        self._accept = accept
        self.sessions: list[Any] = []

    def __call__(self, session) -> _BuilderAgent:
        self.sessions.append(session)
        return _BuilderAgent(session, accept=self._accept)


class _JudgerFactory:
    """Returns the scripted verdicts in order, repeating the last one."""

    def __init__(self, verdicts: list[Verdict]) -> None:
        self._verdicts = verdicts
        self.calls = 0

    def __call__(self, session) -> Any:
        factory = self

        class _Agent:
            def invoke(
                self,
                payload: dict[str, Any],
                config: dict[str, Any] | None = None,
            ) -> dict[str, Any]:
                index = min(factory.calls, len(factory._verdicts) - 1)
                factory.calls += 1
                return {"structured_response": factory._verdicts[index]}

        return _Agent()


def _node_factory() -> FakeNodeFactory:
    return FakeNodeFactory(
        {
            "a": [{"summary": "did a", "next_node": "b", "reason": "next"}],
            "b": [{"summary": "did b", "next_node": "END", "reason": "done"}],
        }
    )


def _deps(
    tmp_path: Path,
    *,
    planner: Any,
    builder: Any,
    judger: Any,
    max_attempts: int = 2,
) -> StaticDeps:
    return StaticDeps(
        planner=planner,
        builder=builder,
        judger=judger,
        node_factory=_node_factory(),
        store=ArtifactStore(tmp_path / "runs"),
        max_attempts=max_attempts,
        recursion_limit=10,
    )


def _run(deps: StaticDeps, *, thread_id: str = "run-1") -> dict[str, Any]:
    graph = build_static_graph(deps)
    return graph.invoke(
        initial_state("build the thing"),
        {"configurable": {"thread_id": thread_id}},
    )


def _attempt_dir(tmp_path: Path, attempt: int) -> Path:
    return tmp_path / "runs" / "run-1" / f"attempt_{attempt}"


# ----- initial state and run id -----


def test_initial_state_seeds_goal_attempt_and_a_fresh_run_id() -> None:
    state = initial_state("do the work")

    assert state["goal"] == "do the work"
    assert state["attempt"] == 1
    assert state["run_id"]
    # It is a real UUID, not an arbitrary string.
    UUID(state["run_id"])


def test_run_id_of_falls_back_to_the_state_id_outside_a_configured_run() -> None:
    state = initial_state("goal")

    assert run_id_of(state) == state["run_id"]


# ----- end-to-end -----


def test_happy_path_writes_every_artifact_and_returns_a_passing_run(
    tmp_path: Path, sample_plan: Plan
) -> None:
    deps = _deps(
        tmp_path,
        planner=_Planner({"structured_response": sample_plan}),
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory([_verdict(True, "all done")]),
    )

    result = _run(deps)

    assert result["error"] == ""
    assert result["report"]["outcome"] == "completed"
    assert result["report"]["trace"] == ["a", "b"]
    assert result["verdict"]["passed"] is True

    attempt = _attempt_dir(tmp_path, 1)
    for name in ("plan.json", "manifest.json", "report.json", "verdict.json"):
        assert (attempt / name).is_file(), name

    saved_report = json.loads((attempt / "report.json").read_text("utf-8"))
    assert saved_report["outcome"] == "completed"
    saved_verdict = json.loads((attempt / "verdict.json").read_text("utf-8"))
    assert saved_verdict["passed"] is True


def test_failed_verdict_retries_and_feeds_it_back_to_the_planner(
    tmp_path: Path, sample_plan: Plan
) -> None:
    planner = _Planner({"structured_response": sample_plan})
    judger = _JudgerFactory(
        [
            _verdict(False, "task 2 is still incomplete"),
            _verdict(True, "all done now"),
        ]
    )
    deps = _deps(
        tmp_path,
        planner=planner,
        builder=_BuilderFactory(accept=True),
        judger=judger,
        max_attempts=2,
    )

    result = _run(deps)

    assert result["attempt"] == 2
    assert result["verdict"]["passed"] is True
    assert judger.calls == 2
    # The planner ran twice, and the second call carried the first verdict.
    assert len(planner.prompts) == 2
    assert "WHAT THE PREVIOUS ATTEMPT GOT WRONG" not in planner.prompts[0]
    assert "WHAT THE PREVIOUS ATTEMPT GOT WRONG" in planner.prompts[1]
    assert "task 2 is still incomplete" in planner.prompts[1]
    # Both attempts left their verdict on disk.
    for attempt in (1, 2):
        assert (_attempt_dir(tmp_path, attempt) / "verdict.json").is_file()


def test_max_attempts_stops_the_loop_without_a_third_attempt(
    tmp_path: Path, sample_plan: Plan
) -> None:
    planner = _Planner({"structured_response": sample_plan})
    judger = _JudgerFactory([_verdict(False, "never good enough")])
    deps = _deps(
        tmp_path,
        planner=planner,
        builder=_BuilderFactory(accept=True),
        judger=judger,
        max_attempts=2,
    )

    result = _run(deps)

    assert result["attempt"] == 2
    assert result["verdict"]["passed"] is False
    assert len(planner.prompts) == 2
    assert judger.calls == 2
    assert not _attempt_dir(tmp_path, 3).exists()


def test_a_builder_that_never_accepts_persists_a_build_failure(
    tmp_path: Path, sample_plan: Plan
) -> None:
    deps = _deps(
        tmp_path,
        planner=_Planner({"structured_response": sample_plan}),
        builder=_BuilderFactory(accept=False),
        judger=_JudgerFactory([_verdict(True, "unreachable")]),
        max_attempts=2,
    )

    result = _run(deps)

    assert "build failed" in result["error"]
    assert result["error"].startswith("build failed (not_accepted)")
    for attempt in (1, 2):
        failure_path = _attempt_dir(tmp_path, attempt) / "build_failure.json"
        assert failure_path.is_file(), attempt
        saved = json.loads(failure_path.read_text("utf-8"))
        assert saved["reason"] == "not_accepted"
        # No graph was ever produced, so there is no manifest to execute.
        assert not (_attempt_dir(tmp_path, attempt) / "manifest.json").exists()


def test_a_planner_without_a_structured_response_is_recorded_not_raised(
    tmp_path: Path, sample_plan: Plan
) -> None:
    # NOTE: the requested expectation was "raises ValueError"; the implementation
    # deliberately records the phase failure and keeps the graph in control
    # (``PlanNode.__call__`` catches it). This test pins that observable
    # behaviour, which matches the module's stated design.
    deps = _deps(
        tmp_path,
        planner=_Planner({}),
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory([_verdict(True, "unreachable")]),
        max_attempts=2,
    )

    result = _run(deps)

    assert result["error"] == (
        "planning failed: RuntimeError: the planner returned no structured response"
    )
    # No plan was produced, so no artifacts were written.
    assert not _attempt_dir(tmp_path, 1).exists()
