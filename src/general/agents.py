"""The General agent template.

One template, one instance per dynamic-graph node. Instances differ only in
their node instructions (and, later, in the skills the Builder grants them).

Shell execution stays disabled until ``src/sandbox/`` exists: a General node must
not run commands against the host, because the dynamic graph is generated at
runtime (ARCHITECTURE §3, ``components/sandbox.md``).
"""

from deepagents import (
    GeneralPurposeSubagentProfile,
    HarnessProfile,
    create_deep_agent,
    register_harness_profile,
)
from langchain.agents.middleware import TodoListMiddleware
from langchain.chat_models import init_chat_model
from langgraph.checkpoint.memory import MemorySaver

from settings import st
from tools import fetch_url, run_query, search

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


def build_general_agent(*, instructions: str | None = None):
    """Build one General instance for a dynamic-graph node.

    Args:
        instructions: The node's own instructions from the `GraphSpec`. They are
            appended to the base policy, never replace it.
    """
    system_prompt = pr.SYSTEM_PROMPT
    if instructions:
        system_prompt += "\nNODE INSTRUCTIONS\n" + instructions.strip() + "\n"

    return create_deep_agent(
        model=init_chat_model(st.general_model, api_key=st.API_KEY),
        system_prompt=system_prompt,
        # The filesystem tools come from deepagents; these three are the shared
        # custom ones. `ask_human` is planner-only.
        tools=[search, fetch_url, run_query],
        checkpointer=memory,
        middleware=[TodoListMiddleware()],
    )


# Default instance: a General node with no node-specific instructions yet.
general = build_general_agent()
