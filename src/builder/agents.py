"""The Builder agent: a deepagents agent bound to one ``BuildSession``.

The agent's tools are the session's operations, so the model can only touch the
build through ``read_plan``/``write_graph``/``check_graph``/``accept_graph``. The
filesystem tools deepagents adds stay available for reading the project; the
rule that `graph.py` is written with ``write_graph`` and not ``write_file`` is
enforced by the prompt, not by removing the tool (see the profile note below).
"""

from __future__ import annotations

from deepagents import (
    GeneralPurposeSubagentProfile,
    HarnessProfile,
    create_deep_agent,
    register_harness_profile,
)
from langchain.chat_models import init_chat_model
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph.state import CompiledStateGraph

from config.settings import st
from middlewares import ChangesState, workspace_middlewares
from workspace import workspace_backend

from .prompts import BUILDER_SYSTEM_PROMPT
from .session import BuildSession
from .tools import build_tools

# Same trim as the planner and the General template: no recursive file deletion,
# no shell execution, no subagent spawning. The harness profile is registered
# per provider and merged globally, so `write_file` and `edit_file` are NOT
# excluded here: doing that would strip them from the General agent too. The
# "use write_graph for graph.py, not write_file" rule therefore lives in
# BUILDER_SYSTEM_PROMPT only.
register_harness_profile(
    st.API_PROVIDER,
    HarnessProfile(
        excluded_tools=frozenset({"delete", "execute"}),
        general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False),
    ),
)

memory = MemorySaver()


def build_builder_agent(*, session: BuildSession) -> CompiledStateGraph:
    """Build the Builder agent bound to ``session`` and one build attempt."""
    return create_deep_agent(
        model=init_chat_model(st.builder_model, api_key=st.API_KEY),
        system_prompt=BUILDER_SYSTEM_PROMPT,
        tools=build_tools(session),
        checkpointer=memory,
        # Without a backend the file tools work on agent state, not the real folder.
        backend=workspace_backend(),
        state_schema=ChangesState,
        middleware=workspace_middlewares(),
    )
