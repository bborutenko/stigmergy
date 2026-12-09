"""The trusted launcher, run for real in a fresh ``-I`` interpreter."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from contracts import Plan

REPO = Path(__file__).resolve().parents[2]
LAUNCHER = REPO / "src" / "workflow" / "launcher.py"


def _valid_graph() -> str:
    return """\
from contracts import NodeBudget, Plan
from workflow import END, Workflow


def build_workflow(plan: Plan) -> Workflow:
    workflow = Workflow(plan)
    first, second = plan.sequence
    budget = NodeBudget(max_steps=1, max_input_tokens=10, max_output_tokens=5)
    a = workflow.node("a", task_id=first, instructions="do a", budget=budget)
    b = workflow.node("b", task_id=second, instructions="do b", budget=budget)
    workflow.entry(a)
    workflow.route(a, [b])
    workflow.route(b, [END])
    return workflow
"""


def _run(
    tmp_path: Path, source: str, plan: Plan
) -> tuple[subprocess.CompletedProcess[str], dict | None]:
    graph = tmp_path / "graph.py"
    plan_path = tmp_path / "plan.json"
    result_path = tmp_path / "result.json"
    graph.write_text(source, encoding="utf-8")
    plan_path.write_text(plan.model_dump_json(), encoding="utf-8")

    completed = subprocess.run(
        [
            sys.executable,
            "-I",
            str(LAUNCHER),
            str(graph),
            str(plan_path),
            str(result_path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    payload = (
        json.loads(result_path.read_text(encoding="utf-8"))
        if result_path.is_file()
        else None
    )
    return completed, payload


def test_launcher_success_writes_manifest(tmp_path: Path, sample_plan: Plan) -> None:
    completed, payload = _run(tmp_path, _valid_graph(), sample_plan)

    assert completed.returncode == 0, completed.stderr
    assert payload is not None
    assert payload["ok"] is True
    assert [node["id"] for node in payload["manifest"]["nodes"]] == ["a", "b"]
    assert payload["manifest"]["entry"] == "a"


def test_launcher_unknown_task_id_exits_one(tmp_path: Path, sample_plan: Plan) -> None:
    source = """\
from contracts import NodeBudget
from workflow import END, Workflow


def build_workflow(plan):
    workflow = Workflow(plan)
    a = workflow.node(
        "a",
        task_id="ghost",
        instructions="do a",
        budget=NodeBudget(max_steps=1, max_input_tokens=1, max_output_tokens=1),
    )
    workflow.entry(a)
    workflow.route(a, [END])
    return workflow
"""
    completed, payload = _run(tmp_path, source, sample_plan)

    assert completed.returncode == 1
    assert payload is not None
    assert payload["ok"] is False
    assert payload["diagnostics"][0]["code"] == "E_TASK_UNKNOWN"


def test_launcher_missing_entrypoint_reports_error(
    tmp_path: Path, sample_plan: Plan
) -> None:
    completed, payload = _run(tmp_path, "value = 1\n", sample_plan)

    assert completed.returncode == 1
    assert payload is not None
    assert payload["diagnostics"][0]["code"] == "E_ENTRYPOINT"


def test_launcher_runtime_error_reports_line(tmp_path: Path, sample_plan: Plan) -> None:
    source = """\
def build_workflow(plan):
    raise TypeError("boom")
"""
    completed, payload = _run(tmp_path, source, sample_plan)

    assert completed.returncode == 1
    assert payload is not None
    diagnostic = payload["diagnostics"][0]
    assert diagnostic["code"] == "E_RUNTIME"
    assert "TypeError" in diagnostic["message"]
    assert diagnostic["line"] == 2


def test_launcher_wrong_argv_count_exits_two(tmp_path: Path) -> None:
    completed = subprocess.run(
        [sys.executable, "-I", str(LAUNCHER)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert completed.returncode == 2
