"""The General agent template and the planner's plan re-export."""

from __future__ import annotations

import pytest

from langgraph.graph.state import CompiledStateGraph

from contracts import NodeResult

# Dummy values only: the module reads settings at import time, and constructing an
# agent must never need a real key or a provider call. ``openrouter`` is the
# provider package installed in this environment.
_DUMMY_ENV = {
    "PLANNER_MODEL": "test/model",
    "GENERAL_MODEL": "test/model",
    "API_PROVIDER": "openrouter",
    "API_KEY": "offline-test-key",
}


@pytest.fixture
def general_agents(monkeypatch: pytest.MonkeyPatch):
    for name, value in _DUMMY_ENV.items():
        monkeypatch.setenv(name, value)
    import general.agents as agents

    return agents


def test_build_general_agent_requires_keyword_arguments(general_agents) -> None:
    with pytest.raises(TypeError):
        general_agents.build_general_agent()  # type: ignore[call-arg]


def test_build_general_agent_with_extended_schema_compiles(general_agents) -> None:
    class ExtendedResult(NodeResult):
        artifact: str

    agent = general_agents.build_general_agent(
        instructions="Do the node.",
        output_schema=ExtendedResult.model_json_schema(),
    )

    assert isinstance(agent, CompiledStateGraph)


def test_general_agent_exposes_execute_and_delete_but_not_task(general_agents) -> None:
    from middlewares import RESTRICTED_FILESYSTEM_TOOLS
    from tests.tool_surface import model_visible_tool_names

    tools = model_visible_tool_names(general_agents.general)

    assert {"execute", "delete"} <= tools
    assert set(RESTRICTED_FILESYSTEM_TOOLS) <= tools
    assert "task" not in tools


def test_default_instructions_are_not_the_base_policy(general_agents) -> None:
    prompts = general_agents.pr
    assert prompts.DEFAULT_INSTRUCTIONS != prompts.SYSTEM_PROMPT
    assert "END" in prompts.DEFAULT_INSTRUCTIONS
    # The node-level default must not repeat the base policy text.
    assert prompts.DEFAULT_INSTRUCTIONS not in prompts.SYSTEM_PROMPT
    assert prompts.SYSTEM_PROMPT not in prompts.DEFAULT_INSTRUCTIONS


def test_general_prompt_does_not_include_the_database_guide(general_agents) -> None:
    from storage.description import DATABASE_GUIDE

    prompts = general_agents.pr
    assert prompts.SYSTEM_PROMPT.count(DATABASE_GUIDE) == 0
    assert DATABASE_GUIDE not in prompts.SYSTEM_PROMPT


def test_module_level_general_is_built(general_agents) -> None:
    assert isinstance(general_agents.general, CompiledStateGraph)


def test_planner_package_reexports_the_contract_plan_and_drops_the_schemas_module() -> None:
    import importlib.util

    from contracts import Plan as ContractPlan
    from contracts import Task as ContractTask
    from planner import Plan as PlannerPlan
    from planner import Task as PlannerTask

    assert PlannerPlan is ContractPlan
    assert PlannerTask is ContractTask

    # The old module is gone, not aliased: no compatibility shim exists.
    assert importlib.util.find_spec("planner.schemas") is None
    with pytest.raises(ModuleNotFoundError):
        import planner.schemas  # noqa: F401
