"""The Builder tools: a JSON-only surface over one BuildSession."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from builder import BuildSession, build_tools, tools as builder_tools
from contracts import Plan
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

EXPECTED_TOOLS = {
    "read_plan",
    "write_graph",
    "check_graph",
    "show_diagnostics",
    "summarize_manifest",
    "accept_graph",
    "report_build_failure",
}


def _session(tmp_path: Path, plan: Plan, *, max_repairs: int = 5) -> BuildSession:
    store = SQLiteStore(":memory:")
    store.start_run("run", "goal")
    store.start_attempt("run", 1)
    return BuildSession(
        plan=plan,
        run_id="run",
        attempt=1,
        store=store,
        workspace=tmp_path,
        max_repairs=max_repairs,
        timeout_s=30.0,
    )


def _tools(session: BuildSession) -> dict[str, Any]:
    return {tool.name: tool for tool in build_tools(session)}


def _call(tool: Any, **kwargs: object) -> dict[str, Any]:
    payload: Any = tool.invoke(kwargs)
    assert isinstance(payload, str)
    return json.loads(payload)


def test_exactly_the_seven_tools_in_order(tmp_path: Path, sample_plan: Plan) -> None:
    names = [tool.name for tool in build_tools(_session(tmp_path, sample_plan))]
    assert names == [
        "read_plan",
        "write_graph",
        "check_graph",
        "show_diagnostics",
        "summarize_manifest",
        "accept_graph",
        "report_build_failure",
    ]
    assert set(names) == EXPECTED_TOOLS


def test_every_tool_returns_a_json_string_even_for_errors(
    tmp_path: Path, sample_plan: Plan
) -> None:
    tools = _tools(_session(tmp_path, sample_plan))

    # A mix of valid calls and deliberately invalid ones: every result must parse.
    _call(tools["read_plan"])
    _call(tools["write_graph"], source="def not_the_entrypoint():\n    pass\n")
    _call(tools["check_graph"], rung="bogus")
    _call(tools["show_diagnostics"], rung="bogus")
    _call(tools["summarize_manifest"])
    _call(tools["accept_graph"])
    _call(tools["report_build_failure"], reason="bogus")


def test_check_graph_rejects_an_unknown_rung_with_the_valid_list(
    tmp_path: Path, sample_plan: Plan
) -> None:
    tools = _tools(_session(tmp_path, sample_plan))

    result = _call(tools["check_graph"], rung="bogus")

    assert result["ok"] is False
    assert result["error"] == "invalid_rung"
    assert result["valid_rungs"] == [
        "source",
        "author",
        "structure",
        "compile",
        "dry_run",
    ]


def test_show_diagnostics_rejects_an_unknown_rung_with_the_valid_list(
    tmp_path: Path, sample_plan: Plan
) -> None:
    tools = _tools(_session(tmp_path, sample_plan))

    result = _call(tools["show_diagnostics"], rung="bogus")

    assert result["ok"] is False
    assert result["error"] == "invalid_rung"
    assert result["valid_rungs"] == [
        "source",
        "author",
        "structure",
        "compile",
        "dry_run",
    ]


def test_report_build_failure_rejects_an_unknown_reason(
    tmp_path: Path, sample_plan: Plan
) -> None:
    tools = _tools(_session(tmp_path, sample_plan))

    result = _call(tools["report_build_failure"], reason="bogus")

    assert result["ok"] is False
    assert result["error"] == "invalid_reason"
    assert "repairs_exhausted" in result["detail"]


def test_check_graph_before_write_graph_reports_invalid_state(
    tmp_path: Path, sample_plan: Plan
) -> None:
    tools = _tools(_session(tmp_path, sample_plan))

    result = _call(tools["check_graph"], rung="dry_run")

    assert result["ok"] is False
    assert result["error"] == "invalid_state"


def test_full_happy_path_through_the_tools(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan)
    tools = _tools(session)

    plan = _call(tools["read_plan"])
    assert plan["sequence"] == ["1", "2"]

    written = _call(tools["write_graph"], source=VALID_SOURCE)
    assert written["ok"] is True
    assert written["repairs_left"] == 5

    checked = _call(tools["check_graph"], rung="dry_run")
    assert checked["ok"] is True, checked
    assert checked["trace"] == ["a", "b"]

    summary = _call(tools["summarize_manifest"])
    assert summary["ok"] is True
    assert summary["entry"] == "a"

    accepted = _call(tools["accept_graph"])
    assert accepted["ok"] is True
    assert accepted["graph_id"].startswith("run:attempt1:")
    assert "manifest.json" in {
        info.name for info in session.store.list_artifacts("run", 1)
    }


# ----- unexpected failures: one log line, JSON error unchanged -----


def test_tools_log_under_the_namespaced_logger() -> None:
    assert builder_tools.logger.name == "stigmergy.builder.tools"


def test_an_unexpected_tool_failure_logs_once_without_its_arguments(capture_logs) -> None:
    class _ExplodingSession:
        def write_graph(self, source: str) -> str:
            raise RuntimeError("kaboom")

    tools = {tool.name: tool for tool in build_tools(_ExplodingSession())}

    with capture_logs("stigmergy.builder.tools") as records:
        result = _call(tools["write_graph"], source="SECRET_SOURCE_CODE")

    assert result == {
        "ok": False,
        "error": "internal_error",
        "detail": "RuntimeError: kaboom",
    }
    (record,) = records
    assert record.levelno == logging.ERROR
    assert record.getMessage() == "builder tool write_graph failed"
    assert record.exc_info is not None
    # The tool's argument must never be part of the log line.
    assert "SECRET_SOURCE_CODE" not in record.getMessage()
