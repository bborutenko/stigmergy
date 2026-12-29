"""The stdio MCP server, exercised as a real child process over JSON-RPC."""

from __future__ import annotations

import json
import os
import select
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from contracts import Plan, RunResult

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
MAIN = SRC / "main.py"

_DUMMY_ENV = {
    "PLANNER_MODEL": "test/planner",
    "GENERAL_MODEL": "test/general",
    "BUILDER_MODEL": "test/builder",
    "JUDGER_MODEL": "test/judger",
    "API_PROVIDER": "testprovider",
    "API_KEY": "offline-test-key",
}


def _env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "LANG": "C.UTF-8",
    }
    env.update(_DUMMY_ENV)
    if extra:
        env.update(extra)
    return env


def _initialize_messages() -> list[dict[str, Any]]:
    return [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    ]


class _Exchange:
    """The result of one stdio JSON-RPC session."""

    def __init__(
        self, returncode: int, stdout: str, stderr: str, parsed: list[dict[str, Any]]
    ) -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.parsed = parsed


def _exchange(
    tmp_path: Path,
    messages: list[dict[str, Any]],
    *,
    script: Path = MAIN,
    extra_env: dict[str, str] | None = None,
) -> _Exchange:
    proc = subprocess.Popen(
        [sys.executable, str(script)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=tmp_path,
        env=_env(extra_env),
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    collected: list[str] = []
    try:
        for message in messages:
            proc.stdin.write(json.dumps(message) + "\n")
            proc.stdin.flush()
            if "id" not in message:
                continue
            while True:
                ready, _, _ = select.select([proc.stdout], [], [], 30)
                if not ready:
                    raise AssertionError(
                        f"timed out waiting for response {message['id']}; "
                        f"stderr: {proc.stderr.read()}"
                    )
                line = proc.stdout.readline()
                if line == "":
                    raise AssertionError(
                        f"server exited before response {message['id']}; "
                        f"stderr: {proc.stderr.read()}"
                    )
                collected.append(line)
                parsed = json.loads(line)
                if parsed.get("id") == message["id"]:
                    break
        proc.stdin.close()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=10)
        remainder = proc.stdout.read()
        stderr = proc.stderr.read()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
    stdout = "".join(collected) + remainder
    parsed_lines = [json.loads(line) for line in stdout.splitlines() if line.strip()]
    return _Exchange(proc.returncode, stdout, stderr, parsed_lines)


def _by_id(parsed: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    return {
        message["id"]: message
        for message in parsed
        if "id" in message
    }


# ----- handshake and discovery -----


def test_stdio_handshake_and_tools_list_over_json_rpc(tmp_path: Path) -> None:
    messages = _initialize_messages() + [
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
    ]

    exchange = _exchange(tmp_path, messages)
    parsed = exchange.parsed

    assert exchange.returncode == 0, exchange.stderr
    assert exchange.stdout.strip(), "server produced no output"
    # Every stdout line is a JSON-RPC 2.0 message; no logs leak onto stdout.
    assert len(parsed) == len(exchange.stdout.splitlines())
    for message in parsed:
        assert message["jsonrpc"] == "2.0"

    responses = _by_id(parsed)
    assert responses[1]["result"]["serverInfo"]["name"] == "stigmergy"
    assert responses[1]["result"]["protocolVersion"]

    tools = responses[2]["result"]["tools"]
    assert {tool["name"] for tool in tools} == {"run", "run_from_plan"}
    by_name = {tool["name"]: tool for tool in tools}

    run_schema = by_name["run"]["inputSchema"]
    assert run_schema["type"] == "object"
    assert run_schema["required"] == ["goal"]
    assert run_schema["properties"]["goal"]["type"] == "string"
    assert "context" in run_schema["properties"]
    assert "default" in run_schema["properties"]["context"]

    plan_tool = by_name["run_from_plan"]
    plan_schema = plan_tool["inputSchema"]
    assert plan_schema["type"] == "object"
    assert plan_schema["required"] == ["plan"]
    assert plan_schema["properties"]["plan"] == {"$ref": "#/$defs/Plan"}
    plan = plan_schema["$defs"]["Plan"]
    assert {"description", "tasks", "sequence"} <= set(plan["properties"])
    assert set(plan["required"]) == {"description", "tasks", "sequence"}
    for field in ("description", "tasks", "sequence"):
        assert plan["properties"][field].get("description"), field
    task = plan_schema["$defs"]["Task"]
    assert {"id", "description"} <= set(task["properties"])
    for field in ("id", "description"):
        assert task["properties"][field].get("description"), field

    assert by_name["run"]["description"]
    assert by_name["run_from_plan"]["description"]


# ----- validation failures -----


@pytest.mark.parametrize(
    ("plan", "expected"),
    [
        (
            {
                "description": "duplicate ids",
                "tasks": [
                    {"id": "1", "description": "first"},
                    {"id": "1", "description": "second"},
                ],
                "sequence": ["1"],
            },
            "duplicate task ids",
        ),
        (
            {
                "description": "bad sequence",
                "tasks": [
                    {"id": "1", "description": "first"},
                    {"id": "2", "description": "second"},
                ],
                "sequence": ["1", "unknown"],
            },
            "sequence",
        ),
    ],
)
def test_run_from_plan_invalid_plan_returns_an_error_result_without_running(
    tmp_path: Path, plan: dict[str, Any], expected: str
) -> None:
    messages = _initialize_messages() + [
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "run_from_plan", "arguments": {"plan": plan}},
        }
    ]

    exchange = _exchange(tmp_path, messages)
    parsed = exchange.parsed

    assert exchange.returncode == 0, exchange.stderr
    response = _by_id(parsed)[3]
    assert response["result"]["isError"] is True
    text = " ".join(
        item["text"] for item in response["result"]["content"]
    )
    assert expected in text
    assert "validation error" in text.lower()
    # Validation happened before any runner invocation, so no run touched disk.
    assert not (tmp_path / ".stigmergy").exists()


# ----- successful tools/call structured content -----


_FAKE_SERVER = """\
import json
import os
import sys

sys.path.insert(0, {src!r})

import server
from contracts import RunResult

_LOG = os.environ["STUB_CALL_LOG"]


def _record(entry):
    with open(_LOG, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\\n")


def fake_run_goal(goal, context=None):
    _record({{"tool": "run", "goal": goal, "context": context}})
    return RunResult(
        run_id="stub-run-goal",
        attempt=2,
        status="passed",
        passed=True,
        summary=f"goal={{goal}} context={{context}}",
        artifacts=["a.txt", "b.txt"],
    )


def fake_run_from_plan(plan):
    _record({{"tool": "run_from_plan", "plan": plan.model_dump(mode="json")}})
    return RunResult(
        run_id="stub-run-plan",
        attempt=1,
        status="not_passed",
        passed=False,
        summary=f"plan={{plan.description}}",
        artifacts=[],
    )


server.runner.run_goal = fake_run_goal
server.runner.run_from_plan = fake_run_from_plan
server.mcp.run()
"""


def test_tools_call_success_returns_run_result_structured_content(
    tmp_path: Path,
) -> None:
    script = tmp_path / "stub_server.py"
    script.write_text(_FAKE_SERVER.format(src=str(SRC)), encoding="utf-8")
    call_log = tmp_path / "calls.jsonl"
    plan = {
        "description": "ship the thing",
        "tasks": [
            {"id": "1", "description": "do the first task"},
            {"id": "2", "description": "do the second task"},
        ],
        "sequence": ["1", "2"],
    }
    messages = _initialize_messages() + [
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "run",
                "arguments": {"goal": "ship it", "context": "be careful"},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "run_from_plan", "arguments": {"plan": plan}},
        },
    ]

    exchange = _exchange(
        tmp_path,
        messages,
        script=script,
        extra_env={"STUB_CALL_LOG": str(call_log)},
    )

    assert exchange.returncode == 0, exchange.stderr
    responses = _by_id(exchange.parsed)
    run_payload = responses[5]["result"]["structuredContent"]
    plan_payload = responses[6]["result"]["structuredContent"]

    assert responses[5]["result"]["isError"] is False
    assert responses[6]["result"]["isError"] is False
    expected_fields = set(RunResult.model_fields)
    assert set(run_payload) == expected_fields
    assert set(plan_payload) == expected_fields
    assert run_payload["run_id"] == "stub-run-goal"
    assert run_payload["attempt"] == 2
    assert run_payload["status"] == "passed"
    assert run_payload["passed"] is True
    assert run_payload["summary"] == "goal=ship it context=be careful"
    assert run_payload["artifacts"] == ["a.txt", "b.txt"]
    assert "artifacts_dir" not in run_payload
    assert plan_payload["run_id"] == "stub-run-plan"
    assert plan_payload["attempt"] == 1
    assert plan_payload["status"] == "not_passed"
    assert plan_payload["passed"] is False
    assert plan_payload["summary"] == "plan=ship the thing"
    assert plan_payload["artifacts"] == []
    assert "artifacts_dir" not in plan_payload

    entries = [
        json.loads(line)
        for line in call_log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert entries == [
        {"tool": "run", "goal": "ship it", "context": "be careful"},
        {
            "tool": "run_from_plan",
            "plan": Plan.model_validate(plan).model_dump(mode="json"),
        },
    ]
