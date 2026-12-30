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


def test_planner_agent_forwards_model_client_kwargs(planner_agents, monkeypatch) -> None:
    import importlib
    from types import SimpleNamespace

    import deepagents
    import langchain.chat_models

    import config.settings

    sentinel_kwargs = {
        "api_key": "offline-test-key",
        "base_url": "https://example.invalid/v1",
        "default_headers": {
            "x-opencode-session": "ses_" + "0" * 32,
            "User-Agent": "stigmergy/1.0",
        },
    }
    captured: dict[str, object] = {}
    model_sentinel = object()

    def fake_init_chat_model(model: str, **kwargs):
        captured["model"] = model
        captured["kwargs"] = kwargs
        return model_sentinel

    def fake_create_deep_agent(**kwargs):
        captured["agent_model"] = kwargs["model"]
        return object()

    fake_st = SimpleNamespace(
        planner_model="openrouter:planner/model",
        model_client_kwargs=sentinel_kwargs,
        EXEC_BACKEND="local",
        WORKSPACE_ROOT=".",
    )

    with monkeypatch.context() as m:
        m.setattr(langchain.chat_models, "init_chat_model", fake_init_chat_model)
        m.setattr(deepagents, "create_deep_agent", fake_create_deep_agent)
        m.setattr(config.settings, "st", fake_st)
        importlib.reload(planner_agents)

    # Restore the module with the real collaborators for any later test.
    importlib.reload(planner_agents)

    assert captured["model"] == "openrouter:planner/model"
    assert captured["kwargs"] == sentinel_kwargs
    assert captured["agent_model"] is model_sentinel
