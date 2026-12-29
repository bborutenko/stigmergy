"""Inspect the tool set an assembled deepagents agent offers its model."""

from __future__ import annotations

import inspect
from typing import Any


def model_visible_tool_names(agent: Any) -> set[str]:
    """Return the names of the tools passed to the agent's chat model.

    ``langchain.agents.create_agent`` builds the model node with a closure over
    ``default_tools``, the exact list placed on each ``ModelRequest``. Reading
    that list checks the model-visible boundary rather than only the ToolNode's
    dispatch table. If the closure shape ever changes, fall back to the ToolNode
    mapping, which carries the same names for these agents.
    """
    model_node = agent.builder.nodes["model"]
    runnable = model_node.runnable
    func = getattr(runnable, "func", None)
    if func is not None:
        closure = inspect.getclosurevars(func)
        tools = closure.nonlocals.get("default_tools")
        if tools is not None:
            return {tool.name for tool in tools}
    tools_node = agent.builder.nodes["tools"].runnable
    return set(tools_node.tools_by_name)
