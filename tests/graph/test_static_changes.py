"""Static-graph change plumbing: retry hand-off, node capture and Execute sink.

The static nodes are exercised directly with small scripted collaborators, so
these tests observe only the state deltas and agent payloads the nodes return.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from contracts import Plan, Rung, TaskVerdict, Verdict
from graph import StaticDeps
from graph.dynamic import FakeNodeFactory
from graph.static import (
    BuildNode,
    ExecuteNode,
    JudgeNode,
    PlanNode,
    RetryNode,
)
from graph.static.prompts import _plan_prompt
from storage import SQLiteStore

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


def _record(path: str, status: str = "modified") -> dict[str, Any]:
    return {
        "path": path,
        "tool": "edit_file",
        "status": status,
        "diff": f"+{path}",
    }


def _deps(
    *,
    planner: Any = None,
    builder: Any = None,
    judger: Any = None,
    node_factory: Any = None,
    store: SQLiteStore | None = None,
) -> StaticDeps:
    return StaticDeps(
        planner=planner,
        builder=builder,
        judger=judger,
        node_factory=node_factory if node_factory is not None else FakeNodeFactory({}),
        store=store if store is not None else SQLiteStore(":memory:"),
        max_attempts=2,
        recursion_limit=10,
    )


def _started_store(run_id: str, attempt: int = 1) -> SQLiteStore:
    store = SQLiteStore(":memory:")
    store.start_run(run_id, "goal")
    store.start_attempt(run_id, attempt)
    return store


# ----- PlanNode: previous_changes in input, not the prompt -----


class _ChangePlanner:
    """A planner stand-in whose thread accumulates changes, like operator.add."""

    def __init__(
        self,
        plan: Plan,
        *,
        appended: list[dict[str, Any]] | None = None,
        fail: bool = False,
    ) -> None:
        self.plan = plan
        self.appended = list(appended or [])
        self.fail = fail
        self.payloads: list[dict[str, Any]] = []
        self.prompts: list[str] = []
        self.threads: dict[str, list[dict[str, Any]]] = {}
        self.get_state_calls: list[Any] = []

    def get_state(self, config: Any) -> Any:
        self.get_state_calls.append(config)
        thread_id = config["configurable"]["thread_id"]
        return SimpleNamespace(values={"changes": list(self.threads.get(thread_id, []))})

    def invoke(
        self, payload: dict[str, Any], config: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        assert config is not None
        thread_id = config["configurable"]["thread_id"]
        self.payloads.append(payload)
        self.prompts.append(payload["messages"][0]["content"])
        cumulative = self.threads.setdefault(thread_id, [])
        cumulative.extend(self.appended)
        if self.fail:
            raise RuntimeError("planner exploded")
        return {
            "structured_response": self.plan,
            "changes": list(cumulative),
        }


def test_plan_node_passes_previous_changes_as_invoke_input_not_prompt(
    sample_plan: Plan,
) -> None:
    planner = _ChangePlanner(sample_plan)
    node = PlanNode(_deps(planner=planner))
    previous = [_record("/previous.txt")]

    delta = node(
        {
            "goal": "build the thing",
            "attempt": 1,
            "run_id": "run-1",
            "previous_changes": previous,
        }
    )

    assert delta["plan"] == sample_plan.model_dump(mode="json")
    assert len(planner.payloads) == 1
    assert planner.payloads[0]["previous_changes"] == previous
    assert "/previous.txt" not in planner.prompts[0]
    assert "previous.txt" not in planner.prompts[0]


def test_plan_node_always_sends_previous_changes_even_when_absent(
    sample_plan: Plan,
) -> None:
    planner = _ChangePlanner(sample_plan)
    node = PlanNode(_deps(planner=planner))

    node({"goal": "build the thing", "attempt": 1, "run_id": "run-1"})

    assert "previous_changes" in planner.payloads[0]
    assert planner.payloads[0]["previous_changes"] == []


def test_plan_prompt_has_no_what_changed_section() -> None:
    state = {
        "goal": "build the thing",
        "attempt": 2,
        "run_id": "run-1",
        "changes": [_record("/current.txt")],
        "previous_changes": [_record("/previous.txt")],
    }

    prompt = _plan_prompt(state)

    assert "build the thing" in prompt
    assert "WHAT CHANGED" not in prompt
    assert "/previous.txt" not in prompt
    assert "/current.txt" not in prompt


def test_plan_node_collects_changes_from_its_result(sample_plan: Plan) -> None:
    planner = _ChangePlanner(sample_plan, appended=[_record("/plan-edit.txt", "created")])
    node = PlanNode(_deps(planner=planner))

    delta = node(
        {
            "goal": "g",
            "attempt": 1,
            "run_id": "run-1",
            "changes": [_record("/earlier.txt")],
        }
    )

    assert delta["changes"] == [
        _record("/earlier.txt"),
        _record("/plan-edit.txt", "created"),
    ]


def test_plan_node_collects_only_new_planner_changes_across_retries(
    sample_plan: Plan,
) -> None:
    planner = _ChangePlanner(sample_plan, appended=[_record("/one.txt", "created")])
    node = PlanNode(_deps(planner=planner))

    first = node({"goal": "g", "attempt": 1, "run_id": "run-1"})
    assert first["changes"] == [_record("/one.txt", "created")]

    planner.appended = [_record("/two.txt", "created")]
    second = node(
        {
            "goal": "g",
            "attempt": 2,
            "run_id": "run-1",
            "changes": first["changes"],
        }
    )

    # The shared planner thread is cumulative, but only the new record is added.
    assert planner.threads["run-1"] == [
        _record("/one.txt", "created"),
        _record("/two.txt", "created"),
    ]
    assert second["changes"] == [
        _record("/one.txt", "created"),
        _record("/two.txt", "created"),
    ]


def test_plan_node_collects_only_new_changes_from_get_state_on_exception(
    sample_plan: Plan,
) -> None:
    planner = _ChangePlanner(sample_plan, appended=[_record("/one.txt", "created")])
    node = PlanNode(_deps(planner=planner))

    first = node({"goal": "g", "attempt": 1, "run_id": "run-1"})
    assert first["changes"] == [_record("/one.txt", "created")]

    planner.appended = [_record("/partial.txt")]
    planner.fail = True
    second = node(
        {
            "goal": "g",
            "attempt": 2,
            "run_id": "run-1",
            "changes": first["changes"],
        }
    )

    assert second["error"] == "planning failed: RuntimeError: planner exploded"
    assert second["changes"] == [
        _record("/one.txt", "created"),
        _record("/partial.txt"),
    ]


def test_plan_node_exception_on_a_fresh_thread_collects_partial_changes(
    sample_plan: Plan,
) -> None:
    planner = _ChangePlanner(
        sample_plan, appended=[_record("/partial.txt", "created")], fail=True
    )
    node = PlanNode(_deps(planner=planner))

    delta = node({"goal": "g", "attempt": 1, "run_id": "run-x"})

    assert "planning failed" in delta["error"]
    assert delta["changes"] == [_record("/partial.txt", "created")]


# ----- RetryNode -----


def test_retry_node_moves_changes_to_previous_changes_and_clears_changes() -> None:
    delta = RetryNode()(
        {
            "attempt": 2,
            "changes": [_record("/this-attempt.txt")],
            "previous_changes": [_record("/older.txt")],
        }
    )

    assert delta == {
        "attempt": 3,
        "previous_changes": [_record("/this-attempt.txt")],
        "changes": [],
    }


def test_retry_node_without_changes_sets_empty_lists() -> None:
    delta = RetryNode()({"attempt": 1})

    assert delta == {"attempt": 2, "previous_changes": [], "changes": []}


# ----- BuildNode -----


class _ChangingBuilderAgent:
    def __init__(
        self,
        session: Any,
        *,
        changes: list[dict[str, Any]],
        accept: bool,
        fail: bool,
    ) -> None:
        self.session = session
        self.changes = list(changes)
        self.accept = accept
        self.fail = fail

    def invoke(
        self, payload: dict[str, Any], config: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if self.accept:
            receipt = json.loads(self.session.write_graph(VALID_SOURCE))
            assert receipt["ok"], receipt
            check = self.session.check(Rung.DRY_RUN)
            assert check.ok, check.diagnostics
            accepted = json.loads(self.session.accept())
            assert accepted["ok"], accepted
        if self.fail:
            raise RuntimeError("builder exploded")
        return {"messages": [], "changes": list(self.changes)}

    def get_state(self, config: Any) -> Any:
        return SimpleNamespace(values={"changes": list(self.changes)})


class _ChangingBuilderFactory:
    def __init__(
        self,
        changes: list[dict[str, Any]],
        *,
        accept: bool = True,
        fail: bool = False,
    ) -> None:
        self.changes = list(changes)
        self.accept = accept
        self.fail = fail

    def __call__(self, *, session: Any) -> _ChangingBuilderAgent:
        return _ChangingBuilderAgent(
            session, changes=self.changes, accept=self.accept, fail=self.fail
        )


def test_build_node_collects_changes_and_appends_to_existing_state(
    sample_plan: Plan,
) -> None:
    store = _started_store("run-x")
    factory = _ChangingBuilderFactory([_record("/built.txt", "created")])
    node = BuildNode(_deps(builder=factory, store=store))

    delta = node(
        {
            "goal": "g",
            "attempt": 1,
            "run_id": "run-x",
            "plan": sample_plan.model_dump(mode="json"),
            "changes": [_record("/earlier.txt")],
        }
    )

    assert delta["error"] == ""
    assert delta["changes"] == [
        _record("/earlier.txt"),
        _record("/built.txt", "created"),
    ]


def test_build_node_collects_changes_on_build_failure_result(
    sample_plan: Plan,
) -> None:
    store = _started_store("run-x")
    factory = _ChangingBuilderFactory(
        [_record("/half-built.txt", "created")], accept=False
    )
    node = BuildNode(_deps(builder=factory, store=store))

    delta = node(
        {
            "goal": "g",
            "attempt": 1,
            "run_id": "run-x",
            "plan": sample_plan.model_dump(mode="json"),
        }
    )

    assert delta["error"].startswith("build failed (not_accepted)")
    assert delta["changes"] == [_record("/half-built.txt", "created")]


def test_build_node_collects_partial_changes_from_get_state_on_exception(
    sample_plan: Plan,
) -> None:
    store = _started_store("run-x")
    factory = _ChangingBuilderFactory(
        [_record("/partial-build.txt")], accept=False, fail=True
    )
    node = BuildNode(_deps(builder=factory, store=store))

    delta = node(
        {
            "goal": "g",
            "attempt": 1,
            "run_id": "run-x",
            "plan": sample_plan.model_dump(mode="json"),
            "changes": [_record("/earlier.txt")],
        }
    )

    assert delta["error"] == "building failed: RuntimeError: builder exploded; " \
        "the builder returned without writing a graph source"
    assert delta["changes"] == [
        _record("/earlier.txt"),
        _record("/partial-build.txt"),
    ]


# ----- JudgeNode -----


class _ChangingJudgerAgent:
    def __init__(
        self,
        verdict: Verdict,
        changes: list[dict[str, Any]],
        *,
        fail: bool,
    ) -> None:
        self.verdict = verdict
        self.changes = list(changes)
        self.fail = fail

    def invoke(
        self, payload: dict[str, Any], config: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if self.fail:
            raise RuntimeError("judger exploded")
        return {
            "structured_response": self.verdict,
            "changes": list(self.changes),
        }

    def get_state(self, config: Any) -> Any:
        return SimpleNamespace(values={"changes": list(self.changes)})


class _ChangingJudgerFactory:
    def __init__(
        self,
        verdict: Verdict,
        changes: list[dict[str, Any]],
        *,
        fail: bool = False,
    ) -> None:
        self.verdict = verdict
        self.changes = list(changes)
        self.fail = fail

    def __call__(self, *, session: Any) -> _ChangingJudgerAgent:
        return _ChangingJudgerAgent(self.verdict, self.changes, fail=self.fail)


def test_judge_node_collects_changes_and_appends_to_existing_state(
    sample_plan: Plan,
) -> None:
    store = _started_store("run-x")
    factory = _ChangingJudgerFactory(
        _verdict(True, "ok"), [_record("/judge-note.txt", "created")]
    )
    node = JudgeNode(_deps(judger=factory, store=store))

    delta = node(
        {
            "goal": "g",
            "attempt": 1,
            "run_id": "run-x",
            "plan": sample_plan.model_dump(mode="json"),
            "changes": [_record("/earlier.txt")],
        }
    )

    assert delta["verdict"]["passed"] is True
    assert delta["changes"] == [
        _record("/earlier.txt"),
        _record("/judge-note.txt", "created"),
    ]


def test_judge_node_collects_partial_changes_on_exception(
    sample_plan: Plan,
) -> None:
    store = _started_store("run-x")
    factory = _ChangingJudgerFactory(
        _verdict(True, "unused"),
        [_record("/partial-judge.txt")],
        fail=True,
    )
    node = JudgeNode(_deps(judger=factory, store=store))

    delta = node(
        {
            "goal": "g",
            "attempt": 1,
            "run_id": "run-x",
            "plan": sample_plan.model_dump(mode="json"),
            "changes": [_record("/earlier.txt")],
        }
    )

    assert delta["error"] == "judging failed: RuntimeError: judger exploded"
    assert delta["changes"] == [
        _record("/earlier.txt"),
        _record("/partial-judge.txt"),
    ]


# ----- ExecuteNode: dynamic node changes through a sink -----


class _SinkingFactory:
    def __init__(
        self,
        scripts: dict[str, dict[str, Any]],
        changes_by_node: dict[str, list[dict[str, Any]]],
        raising: set[str] | None = None,
        sink: Any = None,
    ) -> None:
        self._scripts = scripts
        self._changes = changes_by_node
        self._raising = set(raising or ())
        self._sink = sink

    def with_changes_sink(self, sink: Any) -> _SinkingFactory:
        return _SinkingFactory(
            self._scripts, self._changes, self._raising, sink=sink
        )

    def __call__(self, node: Any) -> Any:
        def invoke(prompt: str) -> dict[str, Any]:
            if self._sink is not None:
                self._sink(list(self._changes.get(node.id, [])))
            if node.id in self._raising:
                raise RuntimeError(f"node {node.id} exploded")
            return dict(self._scripts[node.id])

        return invoke


def _chain_manifest(build_manifest, plan: Plan) -> Any:
    return build_manifest(
        plan,
        [{"id": "a", "task_id": "1"}, {"id": "b", "task_id": "2"}],
        {"a": {"targets": ["b"]}, "b": {"targets": ["END"]}},
        entry="a",
    )


def test_execute_node_collects_dynamic_node_changes_through_the_sink(
    sample_plan: Plan, build_manifest
) -> None:
    store = _started_store("run-x")
    factory = _SinkingFactory(
        {
            "a": {"summary": "did a", "next_node": "b", "reason": "next"},
            "b": {"summary": "did b", "next_node": "END", "reason": "done"},
        },
        {
            "a": [_record("/from-a.txt", "created")],
            "b": [_record("/from-b.txt")],
        },
    )
    deps = _deps(node_factory=factory, store=store)
    manifest = _chain_manifest(build_manifest, sample_plan)

    delta = ExecuteNode(deps)(
        {
            "attempt": 1,
            "run_id": "run-x",
            "plan": sample_plan.model_dump(mode="json"),
            "manifest": manifest.model_dump(mode="json"),
            "changes": [_record("/earlier.txt")],
        }
    )

    assert delta["report"]["outcome"] == "completed"
    assert delta["changes"] == [
        _record("/earlier.txt"),
        _record("/from-a.txt", "created"),
        _record("/from-b.txt"),
    ]


def test_execute_node_keeps_partial_changes_when_the_report_fails(
    sample_plan: Plan, build_manifest
) -> None:
    store = _started_store("run-x")
    factory = _SinkingFactory(
        {
            "a": {"summary": "did a", "next_node": "b", "reason": "next"},
            "b": {"summary": "unused", "next_node": "END", "reason": "unused"},
        },
        {
            "a": [_record("/from-a.txt", "created")],
            "b": [_record("/partial-b.txt")],
        },
        raising={"b"},
    )
    deps = _deps(node_factory=factory, store=store)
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
    assert delta["changes"] == [
        _record("/from-a.txt", "created"),
        _record("/partial-b.txt"),
    ]


def test_execute_node_with_fake_node_factory_still_completes(
    sample_plan: Plan, build_manifest
) -> None:
    store = _started_store("run-x")
    factory = FakeNodeFactory(
        {
            "a": [{"summary": "did a", "next_node": "b", "reason": "next"}],
            "b": [{"summary": "did b", "next_node": "END", "reason": "done"}],
        }
    )
    assert not hasattr(factory, "with_changes_sink")
    deps = _deps(node_factory=factory, store=store)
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
    assert delta["changes"] == []


# ----- general/builder/judger and planner agent wiring -----


_DUMMY_ENV = {
    "PLANNER_MODEL": "test/planner",
    "GENERAL_MODEL": "test/general",
    "BUILDER_MODEL": "test/builder",
    "JUDGER_MODEL": "test/judger",
    "API_PROVIDER": "openrouter",
    "API_KEY": "offline-test-key",
}


def test_planner_agent_uses_planner_state_and_read_changes_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in _DUMMY_ENV.items():
        monkeypatch.setenv(name, value)
    import planner.agents as agents
    import planner.middlewares as planner_middlewares_module
    from tests.tool_surface import model_visible_tool_names

    assert agents.PlannerState is planner_middlewares_module.PlannerState
    assert agents.planner_middlewares is planner_middlewares_module.planner_middlewares
    assert not hasattr(agents, "workspace_middlewares")
    assert not hasattr(agents, "ChangesState")
    input_props = agents.planner.get_input_jsonschema().get("properties", {})
    output_props = agents.planner.get_output_jsonschema().get("properties", {})
    assert "changes" in input_props
    assert "previous_changes" in input_props
    assert "changes" in output_props
    assert "previous_changes" in output_props
    assert "read_changes" in model_visible_tool_names(agents.planner)


def test_general_builder_judger_agents_use_changes_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path, sample_plan: Plan
) -> None:
    for name, value in _DUMMY_ENV.items():
        monkeypatch.setenv(name, value)
    import builder.agents as builder_agents
    import general.agents as general_agents
    import judger.agents as judger_agents
    import middlewares as shared_middlewares
    from contracts import NodeResult
    from storage import SQLiteStore

    for module in (general_agents, builder_agents, judger_agents):
        assert module.ChangesState is shared_middlewares.ChangesState
        assert module.workspace_middlewares is shared_middlewares.workspace_middlewares
        assert not hasattr(module, "PlannerState")
        assert not hasattr(module, "planner_middlewares")
    general_agent = general_agents.build_general_agent(
        instructions="Do the node.", output_schema=NodeResult.model_json_schema()
    )
    store = SQLiteStore(":memory:")
    store.start_run("run", "goal")
    store.start_attempt("run", 1)
    builder_agent = builder_agents.build_builder_agent(
        session=builder_agents.BuildSession(
            plan=sample_plan,
            run_id="run",
            attempt=1,
            store=store,
            workspace=tmp_path,
            max_repairs=1,
            timeout_s=10.0,
        )
    )
    judger_agent = judger_agents.build_judger_agent(
        session=judger_agents.JudgerSession(
            plan=sample_plan, run_id="run", attempt=1, store=store
        )
    )

    for agent in (general_agent, builder_agent, judger_agent):
        props = agent.get_input_jsonschema().get("properties", {})
        assert "changes" in props
        assert "previous_changes" not in props
