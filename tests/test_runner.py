"""The runner entry points, stored artifact names and the MCP instructions.

No model is ever called: the static graph is driven by the scripted agents from
``tests.graph.test_static`` over an in-memory SQLite store, and the workspace
root/logging collaborators are redirected to ``tmp_path``. Artifacts remain in the
SQLite store; the runner creates no files under ``<workspace>/.stigmergy/runs``.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

import runner
from contracts import Plan, RunResult, TaskVerdict, Verdict
from graph import StaticDeps
from storage import RecordNotFound, SQLiteStore, StorageError
from tests.graph.test_static import (
    VALID_SOURCE,
    _BuilderFactory,
    _JudgerFactory,
    _Planner,
    _node_factory,
    _verdict,
)


def _deps(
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
        store=SQLiteStore(":memory:"),
        max_attempts=max_attempts,
        recursion_limit=10,
    )


@pytest.fixture(autouse=True)
def _isolated_workspace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Redirect the runner's workspace and logging to tmp_path for every test."""
    monkeypatch.setattr(runner, "configure_logging", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "workspace_root", lambda: tmp_path)


@pytest.fixture
def patched_runner(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Redirect ``default_deps`` to the scripted deps the test builds."""

    def _wire(deps: StaticDeps) -> Path:
        monkeypatch.setattr(runner, "default_deps", lambda: deps)
        return tmp_path

    return _wire


class _RecordingBuilderFactory(_BuilderFactory):
    """The scripted accepting builder that also records the builder prompts."""

    def __init__(self, *, accept: bool = True) -> None:
        super().__init__(accept=accept)
        self.prompts: list[str] = []

    def __call__(self, *, session):
        agent = super().__call__(session=session)
        original = agent.invoke

        def invoke(payload: dict[str, Any], config: Any = None) -> dict[str, Any]:
            self.prompts.append(payload["messages"][0]["content"])
            return original(payload, config)

        agent.invoke = invoke
        return agent


class _PerAttemptArtifactBuilder(_BuilderFactory):
    """On each attempt, records an attempt-specific artifact alongside the graph."""

    def __call__(self, *, session):
        session.store.save_artifact(
            session.run_id,
            session.attempt,
            f"attempt_{session.attempt}.txt",
            f"attempt {session.attempt}",
        )
        return super().__call__(session=session)


class _FlakyBuilderFactory:
    """Accepts on the listed attempts and fails to produce a source otherwise."""

    def __init__(self, accepts: list[bool]) -> None:
        self._accepts = accepts
        self.sessions: list[Any] = []

    def __call__(self, *, session):
        index = min(len(self.sessions), len(self._accepts) - 1)
        self.sessions.append(session)
        return _BuilderFactory(accept=self._accepts[index])(session=session)


class _ExplodingPlanner:
    """A planner that must never be called on a build-start run."""

    def __init__(self) -> None:
        self.calls = 0

    def invoke(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        raise AssertionError("planner must not be called for run_from_plan")


# ----- runner.run_goal -----


def test_run_goal_full_cycle_returns_passed_result_with_stored_artifacts(
    patched_runner, tmp_path: Path, sample_plan: Plan
) -> None:
    deps = _deps(
        planner=_Planner({"structured_response": sample_plan}),
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory([_verdict(True, "all done")]),
    )
    patched_runner(deps)

    result = runner.run_goal("build the thing")

    assert isinstance(UUID(result.run_id), UUID)
    assert result.attempt == 1
    assert result.status == "passed"
    assert result.passed is True
    assert result.summary == "all done"
    assert result.error == ""
    assert result.plan == sample_plan
    assert result.manifest is not None
    assert result.failure is None
    assert result.report is not None
    assert result.report.outcome == "completed"
    assert result.verdict is not None
    assert result.verdict.passed is True

    expected_artifacts = sorted(
        [
            "plan.json",
            "graph.py",
            "checks.json",
            "manifest.json",
            "report.json",
            "verdict.json",
        ]
    )
    assert result.artifacts == expected_artifacts
    assert not (tmp_path / ".stigmergy" / "runs").exists()
    stored = (
        deps.store.read_artifact(result.run_id, 1, "plan.json").content.decode("utf-8")
    )
    assert json.loads(stored) == sample_plan.model_dump(mode="json")
    assert (
        deps.store.read_artifact(result.run_id, 1, "graph.py").content.decode("utf-8")
        == VALID_SOURCE
    )
    report = deps.store.load_report(result.run_id, 1)
    assert report is not None and report.outcome == "completed"


def test_run_goal_retries_with_planner_feedback(
    patched_runner, tmp_path: Path, sample_plan: Plan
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
    patched_runner(deps)

    result = runner.run_goal("build the thing")

    assert result.attempt == 2
    assert result.status == "passed"
    assert result.passed is True
    assert result.summary == "all done now"
    assert len(planner.prompts) == 2
    assert "WHAT THE PREVIOUS ATTEMPT GOT WRONG" not in planner.prompts[0]
    assert "WHAT THE PREVIOUS ATTEMPT GOT WRONG" in planner.prompts[1]
    assert "task 2 is still incomplete" in planner.prompts[1]
    assert "plan.json" in result.artifacts
    assert not (tmp_path / ".stigmergy" / "runs").exists()


def test_run_goal_artifacts_point_only_to_the_last_attempt(
    patched_runner, tmp_path: Path, sample_plan: Plan
) -> None:
    deps = _deps(
        planner=_Planner({"structured_response": sample_plan}),
        builder=_PerAttemptArtifactBuilder(accept=True),
        judger=_JudgerFactory(
            [
                _verdict(False, "task 2 is still incomplete"),
                _verdict(True, "all done now"),
            ]
        ),
        max_attempts=2,
    )
    patched_runner(deps)

    result = runner.run_goal("build the thing")

    assert result.attempt == 2
    assert "attempt_2.txt" in result.artifacts
    assert "attempt_1.txt" not in result.artifacts
    # Both attempts remain readable in the store, but only the last is reported.
    assert deps.store.read_artifact(result.run_id, 1, "attempt_1.txt").content == (
        b"attempt 1"
    )
    assert deps.store.read_artifact(result.run_id, 2, "attempt_2.txt").content == (
        b"attempt 2"
    )
    # Nothing is materialized on disk; artifacts live only in the store.
    assert not (tmp_path / ".stigmergy" / "runs").exists()


def test_run_goal_failed_final_attempt_has_no_stale_records_or_artifacts(
    patched_runner, tmp_path: Path, sample_plan: Plan
) -> None:
    deps = _deps(
        planner=_Planner({"structured_response": sample_plan}),
        builder=_FlakyBuilderFactory([True, False]),
        judger=_JudgerFactory([_verdict(False, "task 2 is still incomplete")]),
        max_attempts=2,
    )
    patched_runner(deps)

    result = runner.run_goal("build the thing")

    assert result.attempt == 2
    assert result.status == "failed"
    assert result.passed is False
    assert result.error.startswith("build failed (not_accepted)")
    assert result.failure is not None
    assert result.failure.reason == "not_accepted"
    assert result.plan == sample_plan
    # Attempt 1 had a verdict and a report; the failed last attempt must not
    # carry them over.
    assert deps.store.load_verdict(result.run_id, 1) is not None
    assert deps.store.load_report(result.run_id, 1) is not None
    assert result.verdict is None
    assert result.report is None
    assert result.manifest is None

    assert result.artifacts == ["build_failure.json", "plan.json"]
    assert [
        info.name for info in deps.store.list_artifacts(result.run_id, 2)
    ] == ["build_failure.json", "plan.json"]
    assert not (tmp_path / ".stigmergy" / "runs").exists()


def test_run_goal_context_block_reaches_the_planner_prompt(
    patched_runner, sample_plan: Plan
) -> None:
    planner = _Planner({"structured_response": sample_plan})
    deps = _deps(
        planner=planner,
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory([_verdict(True, "all done")]),
        max_attempts=1,
    )
    patched_runner(deps)

    result = runner.run_goal("build the thing", "use only the local database")

    assert result.passed is True
    assert len(planner.prompts) == 1
    assert "ADDITIONAL CONTEXT FROM THE CALLER" in planner.prompts[0]
    assert "use only the local database" in planner.prompts[0]


def test_run_goal_without_context_omits_the_context_block(
    patched_runner, sample_plan: Plan
) -> None:
    planner = _Planner({"structured_response": sample_plan})
    deps = _deps(
        planner=planner,
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory([_verdict(True, "all done")]),
        max_attempts=1,
    )
    patched_runner(deps)

    runner.run_goal("build the thing")

    assert "ADDITIONAL CONTEXT FROM THE CALLER" not in planner.prompts[0]


# ----- runner.run_from_plan -----


def test_run_from_plan_skips_the_planner_and_saves_the_supplied_plan(
    patched_runner, sample_plan: Plan
) -> None:
    planner = _ExplodingPlanner()
    deps = _deps(
        planner=planner,
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory([_verdict(True, "all done")]),
        max_attempts=1,
    )
    patched_runner(deps)

    result = runner.run_from_plan(sample_plan)

    assert planner.calls == 0
    assert result.status == "passed"
    assert result.passed is True
    assert result.plan == sample_plan
    assert deps.store.load_plan(result.run_id, 1) == sample_plan
    assert result.attempt == 1


def test_run_from_plan_retries_in_the_builder_with_previous_feedback(
    patched_runner, sample_plan: Plan
) -> None:
    planner = _ExplodingPlanner()
    builder = _RecordingBuilderFactory(accept=True)
    deps = _deps(
        planner=planner,
        builder=builder,
        judger=_JudgerFactory(
            [
                _verdict(False, "task 2 is still incomplete"),
                _verdict(True, "all done now"),
            ]
        ),
        max_attempts=2,
    )
    patched_runner(deps)

    result = runner.run_from_plan(sample_plan)

    assert planner.calls == 0
    assert result.attempt == 2
    assert result.status == "passed"
    assert result.passed is True
    assert result.summary == "all done now"
    assert len(builder.prompts) == 2
    assert "WHAT THE PREVIOUS ATTEMPT GOT WRONG" not in builder.prompts[0]
    assert "WHAT THE PREVIOUS ATTEMPT GOT WRONG" in builder.prompts[1]
    assert "task 2 is still incomplete" in builder.prompts[1]
    assert "PLAN" in builder.prompts[1]
    for attempt in (1, 2):
        assert deps.store.load_plan(result.run_id, attempt) == sample_plan
    assert result.plan == sample_plan


def test_run_from_plan_build_failure_returns_failure_and_failed_status(
    patched_runner, tmp_path: Path, sample_plan: Plan
) -> None:
    planner = _ExplodingPlanner()
    deps = _deps(
        planner=planner,
        builder=_BuilderFactory(accept=False),
        judger=_JudgerFactory([_verdict(True, "unreachable")]),
        max_attempts=1,
    )
    patched_runner(deps)

    result = runner.run_from_plan(sample_plan)

    assert planner.calls == 0
    assert result.status == "failed"
    assert result.passed is False
    assert result.error.startswith("build failed (not_accepted)")
    assert result.failure is not None
    assert result.failure.reason == "not_accepted"
    assert result.plan == sample_plan
    assert result.verdict is None
    assert result.report is None
    assert result.manifest is None
    assert result.artifacts == ["build_failure.json", "plan.json"]
    assert [
        info.name for info in deps.store.list_artifacts(result.run_id, 1)
    ] == ["build_failure.json", "plan.json"]
    assert not (tmp_path / ".stigmergy" / "runs").exists()


# ----- RunResult and runner helpers contract -----


def _started_store(run_id: str = "run-1", attempt: int = 1) -> SQLiteStore:
    store = SQLiteStore(":memory:")
    store.start_run(run_id, "goal")
    store.start_attempt(run_id, attempt)
    return store


def _state(run_id: str = "run-1", attempt: int = 1, error: str = "") -> Any:
    return {"run_id": run_id, "attempt": attempt, "error": error}


def test_run_result_exposes_artifact_names_but_not_artifacts_dir() -> None:
    assert "artifacts_dir" not in RunResult.model_fields
    assert "artifacts" in RunResult.model_fields


def test_result_populates_sorted_artifact_names_including_empty(
    tmp_path: Path,
) -> None:
    store = _started_store()
    deps = SimpleNamespace(store=store)

    empty = runner._result(deps, _state())
    assert empty.artifacts == []

    store.save_artifact("run-1", 1, "z.txt", "z")
    store.save_artifact("run-1", 1, "a.txt", "a")

    populated = runner._result(deps, _state())
    assert populated.artifacts == ["a.txt", "z.txt"]
    assert not (tmp_path / ".stigmergy" / "runs").exists()


def test_result_maps_status_from_the_stored_verdict_and_error() -> None:
    store = _started_store()
    deps = SimpleNamespace(store=store)

    no_verdict = runner._result(deps, _state())
    assert no_verdict.status == "failed"
    assert no_verdict.passed is False
    assert no_verdict.summary == "run ended without a verdict"

    def _verdict_with(passed: bool) -> Verdict:
        return Verdict(
            passed=passed,
            summary="all done" if passed else "not done",
            per_task=[
                TaskVerdict(
                    task_id="1",
                    status="done" if passed else "incomplete",
                    evidence=["observed"] if passed else [],
                    detail="task 1",
                )
            ],
            discrepancies=[],
        )

    store.save_verdict("run-1", 1, _verdict_with(passed=True))
    passed = runner._result(deps, _state())
    assert passed.status == "passed"
    assert passed.passed is True
    assert passed.summary == "all done"

    store.save_verdict("run-1", 1, _verdict_with(passed=False))
    not_passed = runner._result(deps, _state())
    assert not_passed.status == "not_passed"
    assert not_passed.passed is False
    assert not_passed.summary == "not done"

    failed = runner._result(deps, _state(error="judging failed: boom"))
    assert failed.status == "failed"
    assert failed.passed is False
    assert failed.summary == "judging failed: boom"
    assert failed.error == "judging failed: boom"


def test_result_loads_only_the_last_attempt_records() -> None:
    store = _started_store("run-1", 1)
    store.start_attempt("run-1", 2)
    store.save_artifact("run-1", 1, "old.txt", "old")
    store.save_artifact("run-1", 2, "new.txt", "new")
    deps = SimpleNamespace(store=store)

    result = runner._result(deps, _state(attempt=2))

    assert result.attempt == 2
    assert result.artifacts == ["new.txt"]


def test_load_manifest_returns_none_when_the_attempt_has_no_manifest() -> None:
    store = _started_store()

    assert runner._load_manifest(store, "run-1", 1) is None


def test_load_manifest_returns_the_saved_manifest(
    sample_plan: Plan, build_manifest
) -> None:
    store = _started_store()
    manifest = build_manifest(
        sample_plan,
        [{"id": "a", "task_id": "1"}, {"id": "b", "task_id": "2"}],
        {"a": {"targets": ["b"]}, "b": {"targets": ["END"]}},
        entry="a",
    )
    store.save_manifest("run-1", 1, manifest)

    assert runner._load_manifest(store, "run-1", 1) == manifest


def test_load_manifest_returns_none_only_on_record_not_found() -> None:
    class _MissingStore:
        def load_manifest(self, run_id: str, attempt: int) -> Any:
            raise RecordNotFound("no manifest")

    class _BrokenStore:
        def load_manifest(self, run_id: str, attempt: int) -> Any:
            raise StorageError("database is unusable")

    assert runner._load_manifest(_MissingStore(), "run-1", 1) is None
    with pytest.raises(StorageError):
        runner._load_manifest(_BrokenStore(), "run-1", 1)


def test_server_instructions_mention_artifacts_not_artifacts_dir() -> None:
    import server

    instructions = server.mcp.instructions
    assert "artifacts" in instructions
    assert "artifacts_dir" not in instructions


# ----- run_from_plan save-only contract -----


def test_run_from_plan_saves_the_plan_without_calling_the_planner(
    patched_runner, tmp_path: Path, sample_plan: Plan
) -> None:
    planner = _ExplodingPlanner()
    deps = _deps(
        planner=planner,
        builder=_BuilderFactory(accept=True),
        judger=_JudgerFactory([_verdict(True, "all done")]),
        max_attempts=1,
    )
    patched_runner(deps)

    result = runner.run_from_plan(sample_plan)

    assert result.artifacts == sorted(
        [
            "plan.json",
            "graph.py",
            "checks.json",
            "manifest.json",
            "report.json",
            "verdict.json",
        ]
    )
    assert not (tmp_path / ".stigmergy" / "runs").exists()
