"""The General agent template.

One template, one instance per dynamic-graph node. Instances differ in their
node instructions, in the skills the Builder grants them, and in the structured
result schema the caller supplies.

Shell execution stays disabled for General nodes: a General node must not run
commands against the host, because the dynamic graph is generated at runtime
(ARCHITECTURE §3, ``components/sandbox.md``). The sandbox in ``src/sandbox/``
currently isolates only the Builder's authoring step, not node execution.
"""

from __future__ import annotations

from typing import Any

from deepagents import (
    GeneralPurposeSubagentProfile,
    HarnessProfile,
    create_deep_agent,
    register_harness_profile,
)
from langchain.agents.structured_output import ToolStrategy
from langchain.chat_models import init_chat_model
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph.state import CompiledStateGraph

from contracts import NodeResult
from config.settings import st
from middlewares import ChangesState, workspace_middlewares
from tools import fetch_url, run_query, search
from workspace import workspace_backend

from . import prompts as pr

# Same envelope as the planner: no recursive file deletion, no shell execution,
# no subagent spawning. Registering the same key twice merges the profiles, so
# importing the planner and the General template in one process is safe.
register_harness_profile(
    st.API_PROVIDER,
    HarnessProfile(
        excluded_tools=frozenset({"delete", "execute"}),
        general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False),
    ),
)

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
        model=init_chat_model(st.general_model, api_key=st.API_KEY),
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
