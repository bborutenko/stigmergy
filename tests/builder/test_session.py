"""The build-session state machine: repair budget, checks, summaries, failure."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import builder.session as session_module
from builder import BuildSession, SessionStateError
from contracts import Plan, Rung
from storage import SQLiteStore
from workflow.errors import ErrorCode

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

# A source that parses but imports a denied module: the ladder fails at SOURCE.
DENIED_IMPORT_SOURCE = """\
import os


def build_workflow(plan):
    return plan
"""

# A source that does not parse at all: the ladder fails at SOURCE with E_SYNTAX.
SYNTAX_ERROR_SOURCE = """\
def build_workflow(plan)
    return plan
"""

_MINIMAL_SOURCE = "def build_workflow(plan):\n    return plan\n"


def _store(run_id: str = "run", attempt: int = 1) -> SQLiteStore:
    store = SQLiteStore(":memory:")
    store.start_run(run_id, "test goal")
    store.start_attempt(run_id, attempt)
    return store


def _session(
    tmp_path: Path,
    plan: Plan,
    *,
    run_id: str = "run",
    attempt: int = 1,
    max_repairs: int = 5,
) -> BuildSession:
    return BuildSession(
        plan=plan,
        run_id=run_id,
        attempt=attempt,
        store=_store(run_id, attempt),
        workspace=tmp_path,
        max_repairs=max_repairs,
        timeout_s=30.0,
    )


def _receipt(session: BuildSession, source: str) -> dict[str, Any]:
    return json.loads(session.write_graph(source))


# ----- constructor attributes -----


def test_constructor_arguments_are_readable_plain_attributes(
    tmp_path: Path, sample_plan: Plan
) -> None:
    store = _store("run-7", 3)

    session = BuildSession(
        plan=sample_plan,
        run_id="run-7",
        attempt=3,
        store=store,
        workspace=tmp_path,
        max_repairs=4,
        timeout_s=12.5,
    )

    assert session.plan is sample_plan
    assert session.run_id == "run-7"
    assert session.attempt == 3
    assert session.store is store
    assert session.workspace == tmp_path
    assert session.max_repairs == 4
    assert session.timeout_s == 12.5
    # The refactor made the configuration plain attributes, not computed
    # properties: nothing on the class intercepts these names.
    for name in ("plan", "run_id", "attempt", "store", "max_repairs", "timeout_s"):
        assert not isinstance(getattr(BuildSession, name, None), property)


def test_derived_state_is_still_exposed_as_properties() -> None:
    for name in ("accepted", "repairs", "has_source", "no_progress"):
        assert isinstance(getattr(BuildSession, name), property), name


# ----- repair accounting -----


def test_repair_accounting_counts_the_first_write_as_the_draft(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan, max_repairs=2)

    first = _receipt(session, _MINIMAL_SOURCE)
    assert first["ok"] is True
    assert first["repairs_left"] == 2

    second = _receipt(session, _MINIMAL_SOURCE + "# 1\n")
    assert second["repairs_left"] == 1

    third = _receipt(session, _MINIMAL_SOURCE + "# 2\n")
    assert third["repairs_left"] == 0


def test_write_beyond_the_budget_reports_exhausted_and_persists_failure(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan, max_repairs=2)
    for suffix in ("", "# 1\n", "# 2\n"):
        _receipt(session, _MINIMAL_SOURCE + suffix)

    beyond = json.loads(session.write_graph(_MINIMAL_SOURCE + "# 3\n"))

    assert beyond["ok"] is False
    assert beyond["error"] == "repairs_exhausted"
    assert beyond["failure"]["reason"] == "repairs_exhausted"
    saved = session.store.load_failure("run", 1)
    assert saved is not None
    assert saved.reason == "repairs_exhausted"
    assert session.store.read_artifact("run", 1, "build_failure.json").content
    assert json.loads(
        session.store.read_artifact("run", 1, "build_failure.json").content
    )["reason"] == "repairs_exhausted"


# ----- acceptance -----


def test_write_after_accept_is_refused_and_leaves_graph_unchanged(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan)
    session.write_graph(VALID_SOURCE)
    assert session.check(Rung.DRY_RUN).ok is True
    assert json.loads(session.accept())["ok"] is True

    refused = json.loads(session.write_graph("def changed(plan):\n    pass\n"))

    assert refused["ok"] is False
    assert refused["error"] == "already_accepted"
    assert session.store.load_source("run", 1) == VALID_SOURCE
    assert (
        session.store.read_artifact("run", 1, "graph.py").content.decode("utf-8")
        == VALID_SOURCE
    )


def test_accept_without_a_passing_dry_run_is_refused(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan)
    session.write_graph(VALID_SOURCE)

    result = json.loads(session.accept())

    assert result["ok"] is False
    assert result["error"] == "dry_run_not_passed"
    assert session.accepted is False


def test_accept_writes_all_artifacts_and_builds_graph_id(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan, run_id="run", attempt=1)
    session.write_graph(VALID_SOURCE)
    assert session.check(Rung.DRY_RUN).ok is True

    result = json.loads(session.accept())

    assert result["ok"] is True
    graph_id = result["graph_id"]
    prefix = "run:attempt1:"
    assert graph_id.startswith(prefix)
    sha_part = graph_id[len(prefix) :]
    assert len(sha_part) == 12
    assert all(c in "0123456789abcdef" for c in sha_part)
    assert result["manifest_sha256"].startswith(sha_part)

    names = [info.name for info in session.store.list_artifacts("run", 1)]
    for name in ("plan.json", "graph.py", "checks.json", "manifest.json"):
        assert name in names, name
    assert (
        session.store.read_artifact("run", 1, "graph.py").content.decode("utf-8")
        == VALID_SOURCE
    )


# ----- checks and diagnostics -----


def test_dry_run_on_a_valid_two_node_source_traces_both_nodes(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan)
    session.write_graph(VALID_SOURCE)

    result = session.check(Rung.DRY_RUN)

    assert result.ok is True, result.diagnostics
    assert result.rung == Rung.DRY_RUN
    assert result.trace == ["a", "b"]


def test_second_check_of_an_unchanged_source_is_memoized(
    tmp_path: Path, sample_plan: Plan, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _session(tmp_path, sample_plan)
    session.write_graph(VALID_SOURCE)
    first = session.check(Rung.DRY_RUN)
    assert first.ok is True

    def _boom(*args: object, **kwargs: object) -> object:
        raise AssertionError("run_ladder must not run again for an unchanged source")

    monkeypatch.setattr(session_module, "run_ladder", _boom)

    second = session.check(Rung.DRY_RUN)

    assert second is first


def test_check_returns_the_earlier_rungs_result_instead_of_a_fake_dry_run(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan)
    session.write_graph(DENIED_IMPORT_SOURCE)

    result = session.check(Rung.DRY_RUN)

    assert result.ok is False
    assert result.rung == Rung.SOURCE
    assert [diagnostic.code for diagnostic in result.diagnostics] == [
        "E_IMPORT_DENIED"
    ]


def test_diagnostics_before_any_check_reports_not_checked(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan)
    session.write_graph(VALID_SOURCE)

    result = session.diagnostics(Rung.SOURCE)

    assert result.ok is False
    assert [diagnostic.code for diagnostic in result.diagnostics] == [
        str(ErrorCode.E_NOT_CHECKED)
    ]


def test_diagnostics_after_a_check_returns_the_stored_result(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan)
    session.write_graph(VALID_SOURCE)
    checked = session.check(Rung.SOURCE)

    assert session.diagnostics(Rung.SOURCE) is checked


# ----- summarize -----


def test_summarize_before_a_manifest_returns_an_error(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan)
    session.write_graph(VALID_SOURCE)

    result = json.loads(session.summarize())

    assert result["ok"] is False
    assert result["error"] == "no_manifest"


def test_summarize_after_compile_describes_the_manifest(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan)
    session.write_graph(VALID_SOURCE)
    assert session.check(Rung.DRY_RUN).ok is True

    result = json.loads(session.summarize())

    assert result["ok"] is True
    assert result["entry"] == "a"
    nodes = {node["id"]: node for node in result["nodes"]}
    assert set(nodes) == {"a", "b"}
    assert nodes["a"]["task_id"] == "1"
    assert nodes["a"]["skills"] == []
    assert nodes["a"]["budget"]["max_steps"] == 5
    routes = {route["src"]: route for route in result["routes"]}
    assert routes["a"]["targets"] == ["b"]
    assert routes["b"]["targets"] == ["END"]
    assert result["uncovered_tasks"] == []


def test_summarize_reports_plan_tasks_no_node_claims(
    tmp_path: Path, make_plan, build_manifest
) -> None:
    # The compiled-manifest path cannot produce uncovered tasks (validation
    # rejects them), so exercise the summary calculation directly with a
    # manifest covering only the first of the session's two plan tasks.
    one_task_plan = make_plan(1)
    manifest = build_manifest(
        one_task_plan,
        [{"id": "a", "task_id": "1"}],
        {"a": {"targets": ["END"]}},
        entry="a",
    )
    session = _session(tmp_path, make_plan(2))
    session._manifest = manifest  # type: ignore[attr-defined]

    result = json.loads(session.summarize())

    assert result["uncovered_tasks"] == ["2"]


# ----- failure -----


def test_fail_records_the_last_rung_and_codes(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan, run_id="run", attempt=1)
    session.write_graph(DENIED_IMPORT_SOURCE)
    session.check(Rung.DRY_RUN)

    failure = session.fail("not_accepted")

    assert failure.reason == "not_accepted"
    assert failure.rung == Rung.SOURCE
    assert "E_IMPORT_DENIED" in failure.codes
    saved = json.loads(
        session.store.read_artifact("run", 1, "build_failure.json").content
    )
    assert saved["rung"] == "source"
    assert saved["codes"] == failure.codes


def test_fail_before_any_source_raises(tmp_path: Path, sample_plan: Plan) -> None:
    session = _session(tmp_path, sample_plan)
    with pytest.raises(SessionStateError):
        session.fail("not_accepted")


def test_failure_property_is_none_until_fail_records_one(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan, run_id="run", attempt=1)

    assert session.failure is None

    session.write_graph(DENIED_IMPORT_SOURCE)
    session.check(Rung.DRY_RUN)
    recorded = session.fail("not_accepted")

    assert session.failure is recorded
    assert session.failure.reason == "not_accepted"


def test_write_beyond_the_budget_populates_the_failure_property(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan, max_repairs=1)
    _receipt(session, _MINIMAL_SOURCE)
    _receipt(session, _MINIMAL_SOURCE + "# 1\n")

    assert session.failure is None
    beyond = json.loads(session.write_graph(_MINIMAL_SOURCE + "# 2\n"))

    assert beyond["ok"] is False
    assert session.failure is not None
    assert session.failure.reason == "repairs_exhausted"


# ----- no-progress detection -----

_SAME_FAILURE_SOURCES = [
    SYNTAX_ERROR_SOURCE,
    "def build_workflow(plan)\n    return 1\n",
    "def build_workflow(plan)\n    return 2\n",
]


def _write_and_check(session: BuildSession, source: str) -> None:
    session.write_graph(source)
    result = session.check(Rung.DRY_RUN)
    assert result.ok is False


def test_no_progress_is_false_after_two_failures(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan)
    for source in _SAME_FAILURE_SOURCES[:2]:
        _write_and_check(session, source)

    assert session.no_progress is False


def test_no_progress_is_true_after_three_failures_sharing_rung_and_code(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan)
    for source in _SAME_FAILURE_SOURCES:
        _write_and_check(session, source)

    assert session.no_progress is True


def test_no_progress_is_false_when_the_first_code_differs(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan)
    _write_and_check(session, _SAME_FAILURE_SOURCES[0])
    _write_and_check(session, _SAME_FAILURE_SOURCES[1])
    _write_and_check(session, DENIED_IMPORT_SOURCE)

    assert session.no_progress is False
