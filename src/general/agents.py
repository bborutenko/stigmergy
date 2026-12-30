"""The General agent template.

One template, one instance per dynamic-graph node. Instances differ in their
node instructions, in the skills the Builder grants them, and in the structured
result schema the caller supplies.

A General node gets the full default deepagents filesystem tool set, including
``execute`` (shell in the workspace) and ``delete``; the Planner, Builder and
Judger narrow their own tool lists separately (the Planner keeps ``execute``
for read-only inspection but not ``delete``; Builder and Judger have neither).
Subagent spawning is disabled by the shared provider harness profile.
"""

from __future__ import annotations

from typing import Any

from deepagents import create_deep_agent
from langchain.agents.structured_output import ToolStrategy
from langchain.chat_models import init_chat_model
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph.state import CompiledStateGraph

from contracts import NodeResult
from config.settings import st
from harness import ensure_harness_profile
from middlewares import ChangesState, workspace_middlewares
from tools import fetch_url, run_query, search
from workspace import workspace_backend

from . import prompts as pr

# Shared provider profile (subagent disabled; no excluded tools); the General
# agent deliberately keeps the default FilesystemMiddleware, so `execute` and
# `delete` remain available.
ensure_harness_profile()

memory = MemorySaver()


def build_general_agent(
    *, instructions: str, output_schema: dict[str, Any]
) -> CompiledStateGraph:
    """Build one General instance for a dynamic-graph node.

    Args:
        instructions: The node's own instructions. They are appended to the base
            policy, never replace it.
        output_schema: JSON Schema of the structured result the node must return.
            The caller owns it: a ``NodeResult`` subclass extended with
            node-specific fields is the normal case.
    """
    system_prompt = pr.SYSTEM_PROMPT + "\nNODE INSTRUCTIONS\n" + instructions.strip() + "\n"

    return create_deep_agent(
        model=init_chat_model(st.general_model, **st.model_client_kwargs),
        system_prompt=system_prompt,
        # The filesystem tools come from deepagents; these three are the shared
        # custom ones.
        tools=[search, fetch_url, run_query],
        # The node's final answer is a typed object, not prose: ToolStrategy is a
        # tool call, so it works with every provider. A JSON Schema dict is
        # accepted directly, which lets the caller extend NodeResult per node.
        response_format=ToolStrategy(output_schema),
        checkpointer=memory,
        # Without a backend the file tools work on agent state, not the real folder.
        backend=workspace_backend(),
        state_schema=ChangesState,
        middleware=workspace_middlewares(),
    )


# Default instance: a standalone General node with no node-specific extension of
# the result schema, so it returns the plain `NodeResult`. Its instructions are
# the node-level default only — the base policy is prepended by the factory.
general = build_general_agent(
    instructions=pr.DEFAULT_INSTRUCTIONS,
    output_schema=NodeResult.model_json_schema(),
)
