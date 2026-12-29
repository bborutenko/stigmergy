"""The Planner agent: construction and its restricted filesystem tool set."""

from __future__ import annotations

import pytest
from langgraph.graph.state import CompiledStateGraph

_DUMMY_ENV = {
    "PLANNER_MODEL": "test/model",
    "GENERAL_MODEL": "test/model",
    "BUILDER_MODEL": "test/model",
    "JUDGER_MODEL": "test/judger",
    "API_PROVIDER": "openrouter",
    "API_KEY": "offline-test-key",
}


@pytest.fixture
def planner_agents(monkeypatch: pytest.MonkeyPatch):
    for name, value in _DUMMY_ENV.items():
        monkeypatch.setenv(name, value)
    import planner.agents as agents

    return agents


def test_planner_agent_constructs_a_compiled_graph(planner_agents) -> None:
    assert isinstance(planner_agents.planner, CompiledStateGraph)


def test_planner_agent_exposes_planner_filesystem_tools_including_execute(
    planner_agents,
) -> None:
    from middlewares import PLANNER_FILESYSTEM_TOOLS, RESTRICTED_FILESYSTEM_TOOLS
    from tests.tool_surface import model_visible_tool_names

    tools = model_visible_tool_names(planner_agents.planner)

    assert set(RESTRICTED_FILESYSTEM_TOOLS) <= tools
    assert set(PLANNER_FILESYSTEM_TOOLS) <= tools
    assert "execute" in tools
    assert "delete" not in tools
    assert "task" not in tools
