"""The Judger agent: a deepagents agent bound to one ``JudgerSession``.

The agent's own tools read the plan, list and read the attempt's recorded
artifacts, and check the coverage of a draft verdict. The filesystem tools
deepagents adds stay available for reading the real project, and the final
answer is a typed ``Verdict`` through ``ToolStrategy``.

Read-only is a prompt rule, not a tool restriction: the harness profile is
registered per provider and merged globally, so excluding `write_file` and
`edit_file` here would strip them from the Builder and the General agents too.
This is the same reason the Builder's "use write_graph" rule lives in its prompt
(see ``builder/agents.py``).
"""

from __future__ import annotations

from deepagents import create_deep_agent
from langchain.agents.structured_output import ToolStrategy
from langchain.chat_models import init_chat_model
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph.state import CompiledStateGraph

from contracts import Verdict
from config.settings import st
from harness import ensure_harness_profile
from middlewares import (
    ChangesState,
    restricted_filesystem_middleware,
    workspace_middlewares,
)
from tools import judger_run_query, search
from workspace import workspace_backend

from .prompts import JUDGER_SYSTEM_PROMPT
from .session import JudgerSession
from .tools import build_tools

# Shared provider profile (subagent disabled; no excluded tools); this agent
# narrows its own filesystem tools via restricted_filesystem_middleware (no
# `execute`, no `delete`), so its read-only rule is enforced by
# JUDGER_SYSTEM_PROMPT and by the tool list.
ensure_harness_profile()

memory = MemorySaver()


def build_judger_agent(*, session: JudgerSession) -> CompiledStateGraph:
    """Build the Judger agent bound to ``session`` and one run attempt.

    ``fetch_url`` is not offered: judging is a local, offline check of the files
    and artifacts this run left behind.
    """
    backend = workspace_backend()
    return create_deep_agent(
        model=init_chat_model(st.judger_model, **st.model_client_kwargs),
        system_prompt=JUDGER_SYSTEM_PROMPT,
        tools=[*build_tools(session), search, judger_run_query],
        # The verdict is a typed object, not prose. ToolStrategy is a tool call,
        # so it works with every provider; its validators feed an inconsistent
        # verdict back to the model instead of accepting it.
        response_format=ToolStrategy(Verdict),
        checkpointer=memory,
        # Without a backend the file tools work on agent state, not the real folder.
        backend=backend,
        state_schema=ChangesState,
        middleware=[
            *workspace_middlewares(),
            restricted_filesystem_middleware(backend),
        ],
    )
