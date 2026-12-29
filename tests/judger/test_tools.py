"""The Judger tools: a JSON-only surface over one JudgerSession."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from contracts import Plan, TaskVerdict, Verdict
from judger import JudgerSession, build_tools, tools as judger_tools
from storage import SQLiteStore


def _session(tmp_path: Path, plan: Plan) -> JudgerSession:
    store = SQLiteStore(":memory:")
    store.start_run("run", "goal")
    store.start_attempt("run", 1)
    return JudgerSession(
        plan=plan,
        run_id="run",
        attempt=1,
        store=store,
    )


def _tools(session: JudgerSession) -> dict[str, Any]:
    return {tool.name: tool for tool in build_tools(session)}


def _call(tool: Any, **kwargs: object) -> dict[str, Any]:
    payload: Any = tool.invoke(kwargs)
    assert isinstance(payload, str)
    return json.loads(payload)


def _done(task_id: str) -> TaskVerdict:
    return TaskVerdict(
        task_id=task_id,
        status="done",
        evidence=[f"src/{task_id}.py"],
        detail=f"task {task_id} verified",
    )


def _passing_verdict(ids: list[str]) -> Verdict:
    return Verdict(
        passed=True,
        summary="all tasks done",
        per_task=[_done(task_id) for task_id in ids],
        discrepancies=[],
    )


def test_exactly_the_four_tools_in_order(
    tmp_path: Path, sample_plan: Plan
) -> None:
    names = [tool.name for tool in build_tools(_session(tmp_path, sample_plan))]

    assert names == [
        "read_plan",
        "list_artifacts",
        "read_artifact",
        "check_coverage",
    ]


def test_every_tool_returns_a_json_string_even_for_errors(
    tmp_path: Path, sample_plan: Plan
) -> None:
    tools = _tools(_session(tmp_path, sample_plan))

    # A mix of valid calls and deliberately invalid ones: every result must parse.
    _call(tools["read_plan"])
    _call(tools["list_artifacts"])
    _call(tools["read_artifact"], name="../escape.txt")
    _call(tools["read_artifact"], name="missing.txt")
    _call(tools["check_coverage"], verdict_json="not json")


def test_read_artifact_tool_reports_an_invalid_name(
    tmp_path: Path, sample_plan: Plan
) -> None:
    tools = _tools(_session(tmp_path, sample_plan))

    result = _call(tools["read_artifact"], name="sub/file.txt")

    assert result["ok"] is False
    assert result["error"] == "invalid_artifact_name"


def test_read_artifact_tool_reports_a_missing_file(
    tmp_path: Path, sample_plan: Plan
) -> None:
    tools = _tools(_session(tmp_path, sample_plan))

    result = _call(tools["read_artifact"], name="missing.txt")

    assert result["ok"] is False
    assert result["error"] == "artifact_not_found"


def test_check_coverage_reports_complete_for_a_covering_verdict(
    tmp_path: Path, sample_plan: Plan
) -> None:
    tools = _tools(_session(tmp_path, sample_plan))
    verdict = _passing_verdict(["1", "2"])

    result = _call(tools["check_coverage"], verdict_json=verdict.model_dump_json())

    assert result["ok"] is True
    assert result["complete"] is True
    assert result["errors"] == []


def test_check_coverage_lists_errors_for_an_incomplete_verdict(
    tmp_path: Path, sample_plan: Plan
) -> None:
    tools = _tools(_session(tmp_path, sample_plan))
    verdict = Verdict(
        passed=False,
        summary="task 2 was skipped",
        per_task=[_done("1")],
        discrepancies=[],
    )

    result = _call(tools["check_coverage"], verdict_json=verdict.model_dump_json())

    assert result["ok"] is True
    assert result["complete"] is False
    assert any("'2'" in error for error in result["errors"])


def test_check_coverage_rejects_an_inconsistent_verdict_json(
    tmp_path: Path, sample_plan: Plan
) -> None:
    tools = _tools(_session(tmp_path, sample_plan))
    # passed=True with an incomplete task is rejected by the Verdict contract.
    payload = {
        "passed": True,
        "summary": "dishonest",
        "per_task": [
            {
                "task_id": "1",
                "status": "incomplete",
                "evidence": [],
                "detail": "missing",
            }
        ],
        "discrepancies": [],
    }

    result = _call(tools["check_coverage"], verdict_json=json.dumps(payload))

    assert result["ok"] is False
    assert result["error"] == "invalid_verdict"


# ----- unexpected failures: one log line, JSON error unchanged -----


def test_tools_log_under_the_namespaced_logger() -> None:
    assert judger_tools.logger.name == "stigmergy.judger.tools"


def test_an_unexpected_tool_failure_logs_once_without_its_arguments(capture_logs) -> None:
    class _ExplodingSession:
        def read_artifact(self, name: str) -> str:
            raise RuntimeError("kaboom")

    tools = {tool.name: tool for tool in build_tools(_ExplodingSession())}

    with capture_logs("stigmergy.judger.tools") as records:
        result = _call(tools["read_artifact"], name="SECRET-FILENAME")

    assert result == {
        "ok": False,
        "error": "internal_error",
        "detail": "RuntimeError: kaboom",
    }
    (record,) = records
    assert record.levelno == logging.ERROR
    assert record.getMessage() == "judger tool read_artifact failed"
    assert record.exc_info is not None
    # The tool's argument must never be part of the log line.
    assert "SECRET-FILENAME" not in record.getMessage()
