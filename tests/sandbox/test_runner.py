"""The authoring sandbox: real child processes, no network, no secrets."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from contracts import Plan
from sandbox import run_authoring
from sandbox import runner as sandbox_runner

SRC = Path(__file__).resolve().parents[2] / "src"
HAS_SANDBOX_EXEC = shutil.which("sandbox-exec") is not None

VALID_SOURCE = """\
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


def _run(tmp_path: Path, source: str, plan: Plan, *, timeout_s: float = 5.0):
    return run_authoring(
        source=source, plan=plan, workspace=tmp_path, timeout_s=timeout_s
    )


def test_valid_graph_authors_a_manifest(tmp_path: Path, sample_plan: Plan) -> None:
    result = _run(tmp_path, VALID_SOURCE, sample_plan)

    assert result.ok is True, result.diagnostics
    assert result.exit_code == 0
    assert result.timed_out is False
    assert result.manifest is not None
    assert [node.id for node in result.manifest.nodes] == ["a", "b"]


def test_infinite_loop_times_out(tmp_path: Path, sample_plan: Plan) -> None:
    source = """\
def build_workflow(plan):
    while True:
        pass
"""
    result = _run(tmp_path, source, sample_plan, timeout_s=2.0)

    assert result.ok is False
    assert result.timed_out is True
    assert result.diagnostics[0].code == "E_TIMEOUT"
    assert result.duration_ms >= 1000


def test_network_is_denied(tmp_path: Path, sample_plan: Plan) -> None:
    if not HAS_SANDBOX_EXEC:
        pytest.skip("sandbox-exec is not available on this platform")
    source = """\
import socket


def build_workflow(plan):
    socket.create_connection(("127.0.0.1", 9), timeout=1)
"""
    result = _run(tmp_path, source, sample_plan)

    assert result.ok is False, result.diagnostics
    assert result.diagnostics[0].code == "E_RUNTIME"
    assert "PermissionError" in result.diagnostics[0].message


def test_environment_has_no_api_key(tmp_path: Path, sample_plan: Plan) -> None:
    source = """\
import json
import os
import pathlib

from contracts import NodeBudget
from workflow import END, Workflow


def build_workflow(plan):
    pathlib.Path("env.json").write_text(json.dumps(dict(os.environ)), encoding="utf-8")
    workflow = Workflow(plan)
    first, second = plan.sequence
    budget = NodeBudget(max_steps=1, max_input_tokens=1, max_output_tokens=1)
    a = workflow.node("a", task_id=first, instructions="do a", budget=budget)
    b = workflow.node("b", task_id=second, instructions="do b", budget=budget)
    workflow.entry(a)
    workflow.route(a, [b])
    workflow.route(b, [END])
    return workflow
"""
    result = _run(tmp_path, source, sample_plan)

    assert result.ok is True, result.diagnostics
    captured = json.loads((tmp_path / "env.json").read_text(encoding="utf-8"))
    assert captured, "the child environment was not captured"
    offenders = [name for name in captured if name.endswith("_API_KEY")]
    assert offenders == []


def test_syntax_error_is_e_runtime_with_line(tmp_path: Path, sample_plan: Plan) -> None:
    source = "def build_workflow(plan):\n    pass\nthis is not python\n"
    result = _run(tmp_path, source, sample_plan)

    assert result.ok is False
    diagnostic = result.diagnostics[0]
    assert diagnostic.code == "E_RUNTIME"
    assert diagnostic.path == "graph.py"
    assert diagnostic.line == 3


def test_workflow_error_code_is_surfaced(tmp_path: Path, sample_plan: Plan) -> None:
    source = """\
from workflow import ErrorCode, WorkflowError


def build_workflow(plan):
    raise WorkflowError(ErrorCode.E_TASK_UNKNOWN, "bad task id")
"""
    result = _run(tmp_path, source, sample_plan)

    assert result.ok is False
    assert result.diagnostics[0].code == "E_TASK_UNKNOWN"
    assert "bad task id" in result.diagnostics[0].message


def test_hard_exit_without_result_file_is_runtime_error(
    tmp_path: Path, sample_plan: Plan
) -> None:
    stale = tmp_path / "result.json"
    stale.write_text(json.dumps({"ok": True, "manifest": {}}), encoding="utf-8")
    source = """\
import os


def build_workflow(plan):
    os._exit(0)
"""
    result = _run(tmp_path, source, sample_plan)

    assert result.ok is False
    assert result.diagnostics[0].code == "E_RUNTIME"
    assert "no result file" in result.diagnostics[0].message


def test_missing_sandbox_exec_falls_back(
    tmp_path: Path, sample_plan: Plan, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sandbox_runner.shutil, "which", lambda _name: None)
    result = _run(tmp_path, VALID_SOURCE, sample_plan)

    assert result.ok is True, result.diagnostics
    assert result.exit_code == 0


def test_sibling_modules_cannot_shadow_real_packages(
    tmp_path: Path, sample_plan: Plan
) -> None:
    (tmp_path / "workflow.py").write_text(
        "raise RuntimeError('shadowed workflow')\n", encoding="utf-8"
    )
    (tmp_path / "contracts.py").write_text(
        "raise RuntimeError('shadowed contracts')\n", encoding="utf-8"
    )
    result = _run(tmp_path, VALID_SOURCE, sample_plan)

    assert result.ok is True, result.diagnostics
    assert result.manifest is not None
    assert [node.id for node in result.manifest.nodes] == ["a", "b"]


def test_importing_sandbox_pulls_no_framework() -> None:
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(SRC)!r})\n"
        "import sandbox\n"
        "banned = ('langchain', 'langgraph', 'deepagents')\n"
        "loaded = [name for name in sys.modules if name.split('.')[0] in banned]\n"
        "assert not loaded, loaded\n"
        "print('ok')\n"
    )
    completed = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "ok"
