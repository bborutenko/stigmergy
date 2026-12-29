"""Run the static graph end to end and return a ``RunResult``.

Two plain functions cover the two entry modes: :func:`run_goal` runs the full
``plan → build → execute → judge`` cycle, and :func:`run_from_plan` starts at
``build`` with a caller-supplied plan. Each call builds fresh collaborators and a
fresh uncompiled graph — there is no shared state between calls.

The result is built from the *last* attempt's records in the store, loaded for
that attempt only, so a failed final attempt never carries a previous attempt's
verdict, report or manifest. The attempt's recorded artifacts remain in the
SQLite store, and the result lists their names.
"""

from __future__ import annotations

from typing import Any

from config.logging import configure_logging
from contracts import Plan, RunResult
from graph import (
    StaticState,
    build_static_graph,
    default_deps,
    initial_state,
    initial_state_from_plan,
    run_id_of,
)
from storage import RecordNotFound
from workspace import workspace_root


def run_goal(goal: str, context: str | None = None) -> RunResult:
    """Run plan → build → execute → judge for ``goal``, with optional context."""
    configure_logging(workspace_root())
    deps = default_deps()
    graph = build_static_graph(deps, start_phase="plan")
    state = graph.invoke(initial_state(goal, context or ""))
    return _result(deps, state)


def run_from_plan(plan: Plan) -> RunResult:
    """Skip planning: build, execute and judge the supplied ``plan``."""
    configure_logging(workspace_root())
    deps = default_deps()
    graph = build_static_graph(deps, start_phase="build")
    state = graph.invoke(initial_state_from_plan(plan))
    return _result(deps, state)


def _result(deps: Any, state: StaticState) -> RunResult:
    """Assemble the ``RunResult`` from the last attempt's records in the store."""
    run_id = run_id_of(state)
    attempt = state["attempt"]
    error = state.get("error", "")

    plan = deps.store.load_plan(run_id, attempt)
    manifest = _load_manifest(deps.store, run_id, attempt)
    failure = deps.store.load_failure(run_id, attempt)
    report = deps.store.load_report(run_id, attempt)
    verdict = deps.store.load_verdict(run_id, attempt)
    artifacts = [info.name for info in deps.store.list_artifacts(run_id, attempt)]

    if error:
        status, passed, summary = "failed", False, error
    elif verdict is not None and verdict.passed:
        status, passed, summary = "passed", True, verdict.summary
    elif verdict is not None:
        status, passed, summary = "not_passed", False, verdict.summary
    else:
        status, passed, summary = (
            "failed",
            False,
            error or "run ended without a verdict",
        )

    return RunResult(
        run_id=run_id,
        attempt=attempt,
        status=status,
        passed=passed,
        summary=summary,
        error=error,
        plan=plan,
        manifest=manifest,
        failure=failure,
        report=report,
        verdict=verdict,
        artifacts=artifacts,
    )


def _load_manifest(store: Any, run_id: str, attempt: int) -> Any:
    """The attempt's manifest, or ``None`` when the attempt has none."""
    try:
        return store.load_manifest(run_id, attempt)
    except RecordNotFound:
        return None
