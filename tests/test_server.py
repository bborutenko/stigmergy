"""The module-level MCP server: exactly two tools that delegate to the runner."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

import server
from contracts import RunResult


def _run_result(run_id: str, summary: str) -> RunResult:
    return RunResult(
        run_id=run_id,
        attempt=1,
        status="passed",
        passed=True,
        summary=summary,
        artifacts=[],
    )


def _tools() -> dict[str, Any]:
    return {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}


def test_server_registers_exactly_the_two_tools() -> None:
    tools = _tools()

    assert set(tools) == {"run", "run_from_plan"}
    assert tools["run"].description
    assert "context" in tools["run"].description
    assert tools["run_from_plan"].description


def test_run_tool_schema_requires_goal_and_accepts_optional_context() -> None:
    schema = _tools()["run"].input_schema

    assert schema["type"] == "object"
    assert schema["required"] == ["goal"]
    assert schema["properties"]["goal"]["type"] == "string"
    assert "context" in schema["properties"]
    assert "default" in schema["properties"]["context"]


def test_run_from_plan_tool_schema_requires_a_plan_with_its_fields_described() -> None:
    schema = _tools()["run_from_plan"].input_schema

    assert schema["type"] == "object"
    assert schema["required"] == ["plan"]
    assert schema["properties"]["plan"] == {"$ref": "#/$defs/Plan"}

    plan = schema["$defs"]["Plan"]
    assert set(plan["properties"]) >= {"description", "tasks", "sequence"}
    assert set(plan["required"]) == {"description", "tasks", "sequence"}
    for field in ("description", "tasks", "sequence"):
        assert plan["properties"][field].get("description")

    task = schema["$defs"]["Task"]
    assert {"id", "description"} <= set(task["properties"])
    assert task["properties"]["id"].get("description")


def test_run_tool_delegates_goal_and_context_to_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str | None]] = []
    expected = _run_result("goal-run", "goal summary")

    def fake_run_goal(goal: str, context: str | None = None) -> RunResult:
        calls.append((goal, context))
        return expected

    monkeypatch.setattr(server.runner, "run_goal", fake_run_goal)

    result = asyncio.run(
        server.mcp.call_tool("run", {"goal": "ship it", "context": "be careful"})
    )

    assert calls == [("ship it", "be careful")]
    assert result.is_error is False
    assert result.structured_content == expected.model_dump(mode="json")


def test_run_tool_delegates_a_missing_context_as_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str | None]] = []

    def fake_run_goal(goal: str, context: str | None = None) -> RunResult:
        calls.append((goal, context))
        return _run_result("goal-run", "goal summary")

    monkeypatch.setattr(server.runner, "run_goal", fake_run_goal)

    asyncio.run(server.mcp.call_tool("run", {"goal": "ship it"}))

    assert calls == [("ship it", None)]


def test_run_from_plan_tool_delegates_the_validated_plan_to_runner(
    monkeypatch: pytest.MonkeyPatch, sample_plan
) -> None:
    received: list[Any] = []
    expected = _run_result("plan-run", "plan summary")

    def fake_run_from_plan(plan: Any) -> RunResult:
        received.append(plan)
        return expected

    monkeypatch.setattr(server.runner, "run_from_plan", fake_run_from_plan)

    result = asyncio.run(
        server.mcp.call_tool(
            "run_from_plan", {"plan": sample_plan.model_dump(mode="json")}
        )
    )

    assert received == [sample_plan]
    assert result.is_error is False
    assert result.structured_content == expected.model_dump(mode="json")
