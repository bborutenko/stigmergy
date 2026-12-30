"""The Builder agent: a deepagents agent bound to one ``BuildSession``.

The agent's tools are the session's operations, so the model can only touch the
build through ``read_plan``/``write_graph``/``check_graph``/``accept_graph``. The
filesystem tools deepagents adds stay available for reading the project; the
rule that `graph.py` is written with ``write_graph`` and not ``write_file`` is
enforced by the prompt, not by removing the tool (see the profile note below).
"""

from __future__ import annotations

from deepagents import create_deep_agent
from langchain.chat_models import init_chat_model
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph.state import CompiledStateGraph

from config.settings import st
from harness import ensure_harness_profile
from middlewares import (
    ChangesState,
    restricted_filesystem_middleware,
    workspace_middlewares,
)
from workspace import workspace_backend

from .prompts import BUILDER_SYSTEM_PROMPT
from .session import BuildSession
from .tools import build_tools

# Shared provider profile (subagent disabled; no excluded tools); this agent
# narrows its own filesystem tools via restricted_filesystem_middleware (no
# `execute`, no `delete`). The "use write_graph for graph.py, not write_file"
# rule lives in the prompt.
ensure_harness_profile()

memory = MemorySaver()


def build_builder_agent(*, session: BuildSession) -> CompiledStateGraph:
    """Build the Builder agent bound to ``session`` and one build attempt."""
    backend = workspace_backend()
    return create_deep_agent(
        model=init_chat_model(st.builder_model, **st.model_client_kwargs),
        system_prompt=BUILDER_SYSTEM_PROMPT,
        tools=build_tools(session),
        checkpointer=memory,
        # Without a backend the file tools work on agent state, not the real folder.
        backend=backend,
        state_schema=ChangesState,
        middleware=[
            *workspace_middlewares(),
            restricted_filesystem_middleware(backend),
        ],
    )
