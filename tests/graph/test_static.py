"""The fixed static graph, exercised end to end with scripted agents.

No model is ever called. The planner, the builder and the judger are hand-written
callables; the builder uses the real ``BuildSession`` so the manifest that reaches
the execute phase is a genuinely compiled one, and the node factory is the
deterministic ``FakeNodeFactory``.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest

from contracts import Plan, Rung, TaskVerdict, Verdict
from graph import (
    StaticDeps,
    build_static_graph,
    initial_state,
    initial_state_from_plan,
    run_id_of,
)
from graph.dynamic import FakeNodeFactory
from graph.static import BuildNode, ExecuteNode, JudgeNode
from judger import JudgerSession
from storage import RecordNotFound, SQLiteStore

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

    def __init__(self, session, *, accept: bool, on_invoke=None) -> None:
        self._session = session
        self._accept = accept
        self._on_invoke = on_invoke

    def invoke(
        self, payload: dict[str, Any], config: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if self._on_invoke is not None:
            self._on_invoke(self._session)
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
        self.workspaces_existed_during: list[bool] = []

    def __call__(self, *, session) -> _BuilderAgent:
        self.sessions.append(session)
        return _BuilderAgent(
            session,
            accept=self._accept,
            on_invoke=lambda bound: self.workspaces_existed_during.append(
                bound.workspace.is_dir()
            ),
        )


class _RaisingJudgerFactory:
    """A judger factory whose agent always raises."""

    def __init__(self, error: Exception) -> None:
        self._error = error

    def __call__(self, *, session) -> Any:
        error = self._error

        class _Agent:
            def invoke(
                self,
                payload: dict[str, Any],
                config: dict[str, Any] | None = None,
            ) -> dict[str, Any]:
                raise error

        return _Agent()


class _RaisingNodeFactory:
    """A node factory whose every node raises."""

    def __call__(self, node: Any) -> Any:
        def invoke(prompt: str) -> dict[str, Any]:
            raise RuntimeError("the node agent exploded")

        return invoke


class _JudgerFactory:
    """Returns the scripted verdicts in order, repeating the last one."""

    def __init__(self, verdicts: list[Verdict]) -> None:
        self._verdicts = verdicts
        self.calls = 0

    def __call__(self, *, session) -> Any:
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
    *,
    planner: Any,
    builder: Any,
    judger: Any,
    max_attempts: int = 2,
    store: SQLiteStore | None = None,
    node_factory: Any | None = None,
) -> StaticDeps:
    return StaticDeps(
        planner=planner,
        builder=builder,
        judger=judger,
        node_factory=node_factory if node_factory is not None else _node_factory(),
        store=store if store is not None else SQLiteStore(":memory:"),
        max_attempts=max_attempts,
        recursion_limit=10,
    )


def _run(
    deps: StaticDeps, *, thread_id: str = "run-1", context: str = ""
) -> dict[str, Any]:
    graph = build_static_graph(deps)
    return graph.invoke(
        initial_state("build the thing", context),
        {"configurable": {"thread_id": thread_id}},
    )


def _run_from_plan(
    deps: StaticDeps, plan: Plan, *, thread_id: str = "run-1"
) -> dict[str, Any]:
    graph = build_static_graph(deps, start_phase="build")
    return graph.invoke(
        initial_state_from_plan(plan),
        {"configurable": {"thread_id": thread_id}},
    )


def _artifact_json(store: SQLiteStore, attempt: int, name: str) -> Any:
    return json.loads(store.read_artifact("run-1", attempt, name).content)


# ----- initial state and run id -----


def test_initial_state_seeds_goal_attempt_and_a_fresh_run_id() -> None:
    state = initial_state("do the work")

    assert state["goal"] == "do the work"
    assert state["context"] == ""
    assert state["attempt"] == 1
    assert state["run_id"]
    # It is a real UUID, not an arbitrary string.
    UUID(state["run_id"])


def test_initial_state_carries_the_optional_caller_context() -> None:
    state = initial_state("do the work", "use only the local database")

    assert state["context"] == "use only the local database"


def test_initial_state_from_plan_starts_at_attempt_one_with_the_supplied_plan(
    sample_plan: Plan,
) -> None:
    state = initial_state_from_plan(sample_plan)

    assert state["goal"] == sample_plan.description
    assert state["context"] == ""
    assert state["attempt"] == 1
    assert state["plan"] == sample_plan.model_dump(mode="json")
    UUID(state["run_id"])


def test_run_id_of_falls_back_to_the_state_id_outside_a_configured_run() -> None:
    state = initial_state("goal")

    assert run_id_of(state) == state["run_id"]


# ----- end-to-end -----


def test_happy_path_writes_every_artifact_and_returns_a_passing_run(
    sample_plan: Plan,
) -> None:
    deps = _deps(
        planner=_Planner({"structured_response": sample_plan}),
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory([_verdict(True, "all done")]),
    )

    result = _run(deps)

    assert result["error"] == ""
    assert result["report"]["outcome"] == "completed"
    assert result["report"]["trace"] == ["a", "b"]
    assert result["verdict"]["passed"] is True

    names = {info.name for info in deps.store.list_artifacts("run-1", 1)}
    for name in ("plan.json", "manifest.json", "report.json", "verdict.json"):
        assert name in names, name

    saved_report = _artifact_json(deps.store, 1, "report.json")
    assert saved_report["outcome"] == "completed"
    saved_verdict = _artifact_json(deps.store, 1, "verdict.json")
    assert saved_verdict["passed"] is True


def test_failed_verdict_retries_and_feeds_it_back_to_the_planner(
    sample_plan: Plan,
) -> None:
    planner = _Planner({"structured_response": sample_plan})
    judger = _JudgerFactory(
        [
            _verdict(False, "task 2 is still incomplete"),
            _verdict(True, "all done now"),
        ]
    )
    deps = _deps(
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
    # Both attempts recorded their verdict.
    for attempt in (1, 2):
        assert deps.store.load_verdict("run-1", attempt) is not None


def test_max_attempts_stops_the_loop_without_a_third_attempt(
    sample_plan: Plan,
) -> None:
    planner = _Planner({"structured_response": sample_plan})
    judger = _JudgerFactory([_verdict(False, "never good enough")])
    deps = _deps(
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
    assert deps.store.get_attempt("run-1", 3) is None


def test_a_builder_that_never_accepts_persists_a_build_failure(
    sample_plan: Plan,
) -> None:
    deps = _deps(
        planner=_Planner({"structured_response": sample_plan}),
        builder=_BuilderFactory(accept=False),
        judger=_JudgerFactory([_verdict(True, "unreachable")]),
        max_attempts=2,
    )

    result = _run(deps)

    assert "build failed" in result["error"]
    assert result["error"].startswith("build failed (not_accepted)")
    for attempt in (1, 2):
        failure = deps.store.load_failure("run-1", attempt)
        assert failure is not None, attempt
        assert failure.reason == "not_accepted"
        saved = _artifact_json(deps.store, attempt, "build_failure.json")
        assert saved["reason"] == "not_accepted"
        # No graph was ever produced, so there is no manifest to execute.
        names = {info.name for info in deps.store.list_artifacts("run-1", attempt)}
        assert "manifest.json" not in names


def test_a_planner_without_a_structured_response_is_recorded_not_raised(
    sample_plan: Plan,
) -> None:
    # NOTE: the requested expectation was "raises ValueError"; the implementation
    # deliberately records the phase failure and keeps the graph in control
    # (``PlanNode.__call__`` catches it). This test pins that observable
    # behaviour, which matches the module's stated design.
    deps = _deps(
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
    assert deps.store.list_artifacts("run-1", 1) == []
    assert deps.store.load_plan("run-1", 1) is None


# ----- caller context reaches the planner -----


def test_caller_context_is_included_in_the_planner_prompt(
    sample_plan: Plan,
) -> None:
    planner = _Planner({"structured_response": sample_plan})
    deps = _deps(
        planner=planner,
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory([_verdict(True, "all done")]),
    )

    _run(deps, context="use only the local database")

    assert len(planner.prompts) == 1
    assert "ADDITIONAL CONTEXT FROM THE CALLER" in planner.prompts[0]
    assert "use only the local database" in planner.prompts[0]


def test_feedback_is_preserved_on_a_retry_with_caller_context(
    sample_plan: Plan,
) -> None:
    planner = _Planner({"structured_response": sample_plan})
    judger = _JudgerFactory(
        [
            _verdict(False, "task 2 is still incomplete"),
            _verdict(True, "all done now"),
        ]
    )
    deps = _deps(
        planner=planner,
        builder=_BuilderFactory(accept=True),
        judger=judger,
        max_attempts=2,
    )

    _run(deps, context="constraint A")

    assert "constraint A" in planner.prompts[0]
    assert "constraint A" in planner.prompts[1]
    assert "task 2 is still incomplete" in planner.prompts[1]
    assert "ADDITIONAL CONTEXT FROM THE CALLER" in planner.prompts[1]


# ----- build-start graph: no planner, plan saved every attempt -----


def test_run_from_plan_skips_the_planner_and_builds_the_supplied_plan(
    sample_plan: Plan,
) -> None:
    planner = _Planner({"structured_response": sample_plan})
    deps = _deps(
        planner=planner,
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory([_verdict(True, "all done")]),
    )

    result = _run_from_plan(deps, sample_plan)

    assert planner.prompts == []
    assert result["error"] == ""
    assert result["verdict"]["passed"] is True
    assert deps.store.load_plan("run-1", 1) == sample_plan


def test_build_start_retry_returns_to_the_builder_with_feedback(
    sample_plan: Plan,
) -> None:
    planner = _Planner({"structured_response": sample_plan})
    builder = _BuilderFactory(accept=True)
    judger = _JudgerFactory(
        [
            _verdict(False, "task 2 is still incomplete"),
            _verdict(True, "all done now"),
        ]
    )
    deps = _deps(
        planner=planner,
        builder=builder,
        judger=judger,
        max_attempts=2,
    )

    result = _run_from_plan(deps, sample_plan)

    assert planner.prompts == []
    assert result["attempt"] == 2
    assert result["verdict"]["passed"] is True
    assert len(builder.sessions) == 2
    # The second builder session got feedback from the first attempt. The
    # factory only sees sessions, so inspect the builder prompt recorded by
    # hooking the agent class: sessions preserve the supplied plan.
    assert deps.store.load_plan("run-1", 1) == sample_plan
    assert deps.store.load_plan("run-1", 2) == sample_plan


def test_build_start_retry_prompt_contains_the_previous_verdict(
    sample_plan: Plan,
) -> None:
    prompts: list[str] = []

    class _RecordingBuilder(_BuilderFactory):
        def __call__(self, *, session):
            agent = super().__call__(session=session)
            original = agent.invoke

            def invoke(payload, config=None):
                prompts.append(payload["messages"][0]["content"])
                return original(payload, config)

            agent.invoke = invoke
            return agent

    deps = _deps(
        planner=_Planner({"structured_response": sample_plan}),
        builder=_RecordingBuilder(accept=True),
        judger=_JudgerFactory(
            [
                _verdict(False, "task 2 is still incomplete"),
                _verdict(True, "all done now"),
            ]
        ),
        max_attempts=2,
    )

    _run_from_plan(deps, sample_plan)

    assert len(prompts) == 2
    assert "WHAT THE PREVIOUS ATTEMPT GOT WRONG" not in prompts[0]
    assert "WHAT THE PREVIOUS ATTEMPT GOT WRONG" in prompts[1]
    assert "task 2 is still incomplete" in prompts[1]


def test_plan_json_is_saved_for_every_attempt_including_build_failures(
    sample_plan: Plan,
) -> None:
    deps = _deps(
        planner=_Planner({"structured_response": sample_plan}),
        builder=_BuilderFactory(accept=False),
        judger=_JudgerFactory([_verdict(True, "unreachable")]),
        max_attempts=2,
    )

    result = _run_from_plan(deps, sample_plan)

    assert "build failed" in result["error"]
    for attempt in (1, 2):
        assert deps.store.load_plan("run-1", attempt) == sample_plan
        assert "plan.json" in {
            info.name for info in deps.store.list_artifacts("run-1", attempt)
        }
        assert deps.store.load_failure("run-1", attempt) is not None


# ----- graph reuse -----


def test_compiled_graph_has_no_checkpointer_and_can_be_reused(
    sample_plan: Plan,
) -> None:
    planner = _Planner({"structured_response": sample_plan})
    deps = _deps(
        planner=planner,
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory([_verdict(True, "all done")]),
    )
    graph = build_static_graph(deps)

    assert graph.checkpointer is None

    first = graph.invoke(initial_state("first goal"))
    second = graph.invoke(initial_state("second goal"))

    assert first["run_id"] != second["run_id"]
    assert first["verdict"]["passed"] is True
    assert second["verdict"]["passed"] is True
    # No state leaked between independent invocations: two fresh runs stored.
    assert deps.store.get_run(first["run_id"]) is not None
    assert deps.store.get_run(second["run_id"]) is not None


# ----- store lifecycle and statuses -----


def _chain_manifest(build_manifest, plan: Plan) -> Any:
    return build_manifest(
        plan,
        [{"id": "a", "task_id": "1"}, {"id": "b", "task_id": "2"}],
        {"a": {"targets": ["b"]}, "b": {"targets": ["END"]}},
        entry="a",
    )


def test_happy_path_records_run_attempt_and_goal_in_the_store(
    sample_plan: Plan,
) -> None:
    deps = _deps(
        planner=_Planner({"structured_response": sample_plan}),
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory([_verdict(True, "all done")]),
    )

    _run(deps)

    run = deps.store.get_run("run-1")
    assert run is not None
    assert run.status == "completed"
    assert run.goal == "build the thing"
    assert run.reason == "all done"
    assert run.finished_at is not None
    assert deps.store.get_goal("run-1") == "build the thing"

    attempts = deps.store.list_attempts("run-1")
    assert [attempt.attempt for attempt in attempts] == [1]
    assert attempts[0].status == "passed"
    assert attempts[0].started_at
    assert attempts[0].finished_at is not None


def test_happy_path_stores_every_record_and_canonical_artifact(
    sample_plan: Plan,
) -> None:
    deps = _deps(
        planner=_Planner({"structured_response": sample_plan}),
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory([_verdict(True, "all done")]),
    )

    _run(deps)

    assert deps.store.load_plan("run-1", 1) == sample_plan
    assert deps.store.load_source("run-1", 1) == VALID_SOURCE
    checks = deps.store.load_checks("run-1", 1)
    assert checks
    assert any(check.rung == Rung.DRY_RUN and check.ok for check in checks)
    assert deps.store.load_manifest("run-1", 1) is not None
    report = deps.store.load_report("run-1", 1)
    assert report is not None
    assert report.outcome == "completed"
    verdict = deps.store.load_verdict("run-1", 1)
    assert verdict is not None
    assert verdict.passed is True

    names = {info.name for info in deps.store.list_artifacts("run-1", 1)}
    for name in (
        "plan.json",
        "graph.py",
        "checks.json",
        "manifest.json",
        "report.json",
        "verdict.json",
    ):
        assert name in names, name


def test_build_node_marks_the_attempt_built_and_removes_the_scratch_workspace(
    sample_plan: Plan,
) -> None:
    factory = _BuilderFactory(accept=True)
    deps = _deps(
        planner=_Planner({}),
        builder=factory,
        judger=_JudgerFactory([_verdict(True, "unreachable")]),
    )
    node = BuildNode(deps)

    delta = node(
        {
            "goal": "build the thing",
            "attempt": 1,
            "run_id": "run-x",
            "plan": sample_plan.model_dump(mode="json"),
        }
    )

    assert delta["error"] == ""
    assert deps.store.get_attempt("run-x", 1).status == "built"
    assert deps.store.load_manifest("run-x", 1) is not None
    assert deps.store.load_plan("run-x", 1) == sample_plan
    # The scratch directory existed while the builder ran and is gone after.
    assert factory.workspaces_existed_during == [True]
    assert len(factory.sessions) == 1
    assert not factory.sessions[0].workspace.exists()


def test_build_node_failure_marks_build_failed_and_removes_the_scratch_workspace(
    sample_plan: Plan,
) -> None:
    factory = _BuilderFactory(accept=False)
    deps = _deps(
        planner=_Planner({}),
        builder=factory,
        judger=_JudgerFactory([_verdict(True, "unreachable")]),
    )
    node = BuildNode(deps)

    delta = node(
        {
            "goal": "build the thing",
            "attempt": 1,
            "run_id": "run-x",
            "plan": sample_plan.model_dump(mode="json"),
        }
    )

    assert delta["error"].startswith("build failed (not_accepted)")
    attempt = deps.store.get_attempt("run-x", 1)
    assert attempt is not None
    assert attempt.status == "build_failed"
    assert attempt.finished_at is not None
    failure = deps.store.load_failure("run-x", 1)
    assert failure is not None
    assert failure.reason == "not_accepted"
    with pytest.raises(RecordNotFound):
        deps.store.load_manifest("run-x", 1)
    assert factory.workspaces_existed_during == [True]
    assert not factory.sessions[0].workspace.exists()


def test_execute_node_stores_a_completed_report_and_executed_status(
    sample_plan: Plan, build_manifest
) -> None:
    store = SQLiteStore(":memory:")
    store.start_run("run-x", "goal")
    store.start_attempt("run-x", 1)
    deps = _deps(
        planner=_Planner({}),
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory([_verdict(True, "unreachable")]),
        store=store,
    )
    manifest = _chain_manifest(build_manifest, sample_plan)

    delta = ExecuteNode(deps)(
        {
            "attempt": 1,
            "run_id": "run-x",
            "plan": sample_plan.model_dump(mode="json"),
            "manifest": manifest.model_dump(mode="json"),
        }
    )

    assert delta["report"]["outcome"] == "completed"
    report = store.load_report("run-x", 1)
    assert report is not None
    assert report.outcome == "completed"
    assert report.trace == ["a", "b"]
    assert store.get_attempt("run-x", 1).status == "executed"


def test_execute_node_stores_a_failed_report_and_failed_status(
    sample_plan: Plan, build_manifest
) -> None:
    store = SQLiteStore(":memory:")
    store.start_run("run-x", "goal")
    store.start_attempt("run-x", 1)
    deps = _deps(
        planner=_Planner({}),
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory([_verdict(True, "unreachable")]),
        store=store,
        node_factory=_RaisingNodeFactory(),
    )
    manifest = _chain_manifest(build_manifest, sample_plan)

    delta = ExecuteNode(deps)(
        {
            "attempt": 1,
            "run_id": "run-x",
            "plan": sample_plan.model_dump(mode="json"),
            "manifest": manifest.model_dump(mode="json"),
        }
    )

    assert delta["report"]["outcome"] == "failed"
    report = store.load_report("run-x", 1)
    assert report is not None
    assert report.outcome == "failed"
    assert "node failure" in report.summary
    attempt = store.get_attempt("run-x", 1)
    assert attempt is not None
    assert attempt.status == "failed"
    assert attempt.reason == report.summary


def test_judge_exception_records_an_attempt_error_and_fails_the_run(
    sample_plan: Plan,
) -> None:
    deps = _deps(
        planner=_Planner({"structured_response": sample_plan}),
        builder=_BuilderFactory(accept=True),
        judger=_RaisingJudgerFactory(RuntimeError("judger exploded")),
        max_attempts=2,
    )

    result = _run(deps)

    assert result["error"] == "judging failed: RuntimeError: judger exploded"
    attempts = deps.store.list_attempts("run-1")
    assert [attempt.attempt for attempt in attempts] == [1, 2]
    for attempt in attempts:
        assert attempt.status == "failed"
        assert attempt.reason == "judging failed: RuntimeError: judger exploded"
        assert attempt.finished_at is not None
        assert deps.store.load_verdict("run-1", attempt.attempt) is None
        # The execute phase did run and persisted its report.
        assert deps.store.load_report("run-1", attempt.attempt) is not None
    run = deps.store.get_run("run-1")
    assert run is not None
    assert run.status == "failed"
    assert run.reason == result["error"]
    assert run.finished_at is not None


def test_planning_failure_records_attempt_errors_and_keeps_the_goal(
    sample_plan: Plan,
) -> None:
    deps = _deps(
        planner=_Planner({}),
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory([_verdict(True, "unreachable")]),
        max_attempts=2,
    )

    result = _run(deps)

    attempts = deps.store.list_attempts("run-1")
    assert [attempt.attempt for attempt in attempts] == [1, 2]
    for attempt in attempts:
        assert attempt.status == "failed"
        assert attempt.reason == (
            "planning failed: RuntimeError: the planner returned no structured response"
        )
        assert attempt.finished_at is not None
    run = deps.store.get_run("run-1")
    assert run is not None
    assert run.status == "failed"
    assert run.reason == result["error"]
    assert run.finished_at is not None
    assert deps.store.get_goal("run-1") == "build the thing"


def test_build_failure_records_attempt_statuses_and_the_run_failure(
    sample_plan: Plan,
) -> None:
    factory = _BuilderFactory(accept=False)
    deps = _deps(
        planner=_Planner({"structured_response": sample_plan}),
        builder=factory,
        judger=_JudgerFactory([_verdict(True, "unreachable")]),
        max_attempts=2,
    )

    result = _run(deps)

    assert result["error"].startswith("build failed (not_accepted)")
    attempts = deps.store.list_attempts("run-1")
    assert [attempt.attempt for attempt in attempts] == [1, 2]
    for attempt in attempts:
        assert attempt.status == "build_failed"
        assert "not_accepted" in attempt.reason
        assert attempt.finished_at is not None
    run = deps.store.get_run("run-1")
    assert run is not None
    assert run.status == "failed"
    assert run.reason == result["error"]
    assert run.finished_at is not None
    assert deps.store.get_goal("run-1") == "build the thing"
    # The scratch workspaces existed during build and were removed afterwards.
    assert factory.workspaces_existed_during == [True, True]
    assert all(not session.workspace.exists() for session in factory.sessions)


def test_retry_history_stores_each_attempt_and_final_completed_status(
    sample_plan: Plan,
) -> None:
    deps = _deps(
        planner=_Planner({"structured_response": sample_plan}),
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory(
            [
                _verdict(False, "task 2 is still incomplete"),
                _verdict(True, "all done now"),
            ]
        ),
        max_attempts=2,
    )

    result = _run(deps)

    assert result["report"]["outcome"] == "completed"
    attempts = deps.store.list_attempts("run-1")
    assert [attempt.attempt for attempt in attempts] == [1, 2]
    assert [attempt.status for attempt in attempts] == ["rejected", "passed"]
    assert all(attempt.finished_at is not None for attempt in attempts)
    verdicts = deps.store.list_verdicts("run-1")
    assert [verdict.summary for verdict in verdicts] == [
        "task 2 is still incomplete",
        "all done now",
    ]
    run = deps.store.get_run("run-1")
    assert run is not None
    assert run.status == "completed"
    assert run.reason == "all done now"


def test_retry_budget_exhaustion_marks_the_run_failed(sample_plan: Plan) -> None:
    deps = _deps(
        planner=_Planner({"structured_response": sample_plan}),
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory([_verdict(False, "never good enough")]),
        max_attempts=2,
    )

    _run(deps)

    attempts = deps.store.list_attempts("run-1")
    assert [attempt.status for attempt in attempts] == ["rejected", "rejected"]
    assert all(attempt.finished_at is not None for attempt in attempts)
    assert len(deps.store.list_verdicts("run-1")) == 2
    run = deps.store.get_run("run-1")
    assert run is not None
    assert run.status == "failed"
    assert run.reason == "never good enough"
    assert run.finished_at is not None


def test_build_start_creates_run_and_attempt_rows_without_the_planner(
    sample_plan: Plan,
) -> None:
    planner = _Planner({"structured_response": sample_plan})
    deps = _deps(
        planner=planner,
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory(
            [
                _verdict(False, "task 2 is still incomplete"),
                _verdict(True, "all done now"),
            ]
        ),
        max_attempts=2,
    )

    _run_from_plan(deps, sample_plan)

    assert planner.prompts == []
    run = deps.store.get_run("run-1")
    assert run is not None
    assert run.status == "completed"
    assert run.goal == sample_plan.description
    attempts = deps.store.list_attempts("run-1")
    assert [attempt.attempt for attempt in attempts] == [1, 2]
    assert [attempt.status for attempt in attempts] == ["rejected", "passed"]
    assert deps.store.load_plan("run-1", 1) == sample_plan
    assert deps.store.load_plan("run-1", 2) == sample_plan


def test_no_run_directory_or_artifact_files_are_created(
    tmp_path, sample_plan: Plan
) -> None:
    db_name = "stigmergy.db"
    store = SQLiteStore(tmp_path / db_name)
    try:
        deps = _deps(
            planner=_Planner({"structured_response": sample_plan}),
            builder=_BuilderFactory(accept=True),
            judger=_JudgerFactory([_verdict(True, "all done")]),
            store=store,
        )
        _run(deps)
    finally:
        store.close()

    directories = [path for path in tmp_path.rglob("*") if path.is_dir()]
    files = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert directories == []
    assert {path.name for path in files} <= {
        db_name,
        f"{db_name}-wal",
        f"{db_name}-shm",
    }


def test_e2e_reconstructs_the_run_from_a_reopened_database(
    tmp_path, sample_plan: Plan
) -> None:
    db_path = tmp_path / "stigmergy.db"
    store = SQLiteStore(db_path)
    deps = _deps(
        planner=_Planner({"structured_response": sample_plan}),
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory([_verdict(True, "all done")]),
        store=store,
    )
    _run(deps)
    store.close()

    assert [path for path in tmp_path.rglob("*") if path.is_dir()] == []

    reopened = SQLiteStore(db_path)
    try:
        assert reopened.get_goal("run-1") == "build the thing"
        run = reopened.get_run("run-1")
        assert run is not None
        assert run.status == "completed"
        attempts = reopened.list_attempts("run-1")
        assert [attempt.attempt for attempt in attempts] == [1]
        assert attempts[0].status == "passed"
        assert attempts[0].finished_at is not None
        assert reopened.load_plan("run-1", 1) == sample_plan
        assert reopened.load_source("run-1", 1) == VALID_SOURCE
        checks = reopened.load_checks("run-1", 1)
        assert any(check.rung == Rung.DRY_RUN and check.ok for check in checks)
        assert reopened.load_manifest("run-1", 1) is not None
        report = reopened.load_report("run-1", 1)
        assert report is not None
        assert report.outcome == "completed"
        verdict = reopened.load_verdict("run-1", 1)
        assert verdict is not None
        assert verdict.passed is True
        names = [info.name for info in reopened.list_artifacts("run-1", 1)]
        for expected in (
            "plan.json",
            "graph.py",
            "checks.json",
            "manifest.json",
            "report.json",
            "verdict.json",
        ):
            assert expected in names, expected

        session = JudgerSession(
            plan=sample_plan, run_id="run-1", attempt=1, store=reopened
        )
        listing = json.loads(session.list_artifacts())
        assert listing == {"ok": True, "files": names}
        assert "directory" not in listing
        plan_read = json.loads(session.read_artifact("plan.json"))
        assert plan_read["ok"] is True
        assert json.loads(plan_read["content"]) == sample_plan.model_dump(mode="json")
        graph_read = json.loads(session.read_artifact("graph.py"))
        assert graph_read["ok"] is True
        assert graph_read["content"] == VALID_SOURCE
        missing = json.loads(session.read_artifact("missing.txt"))
        assert missing["ok"] is False
        assert missing["error"] == "artifact_not_found"
        assert missing["available"] == names
    finally:
        reopened.close()
