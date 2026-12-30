from deepagents import create_deep_agent
from langchain.chat_models import init_chat_model
from langchain.agents.structured_output import ToolStrategy
from langgraph.checkpoint.memory import MemorySaver

from config.settings import st
from harness import ensure_harness_profile
from middlewares import PLANNER_FILESYSTEM_TOOLS, restricted_filesystem_middleware
from tools import fetch_url, run_query, search
from workspace import workspace_backend
from contracts import Plan

from . import prompts as pr
from .middlewares import PlannerState, planner_middlewares
from .tools import read_changes

# Shared provider profile (subagent disabled; no excluded tools); per-agent
# tool sets come from the FilesystemMiddleware allowlists (Planner: the six
# restricted tools plus `execute`; Builder/Judger: the six; General: the
# default full set including `execute` and `delete`).
ensure_harness_profile()

memory = MemorySaver()

# create_deep_agent automatically adds the built-in filesystem tools, but a
# Planner may only see the finite set in PLANNER_FILESYSTEM_TOOLS (the six
# restricted tools plus `execute` for read-only shell inspection, and still no
# `delete`), so we supply a restricted FilesystemMiddleware in place of the
# default one. The custom tools below cover what those cannot do.
# The model is initialized explicitly so the API key from settings is passed
# through (pydantic-settings does not export .env into os.environ).
# The final answer is the typed `Plan` object (contracts/plans.py), not prose:
# ToolStrategy works with every provider (it is a tool call), whereas a provider
# strategy would depend on native JSON-schema support.
_planner_backend = workspace_backend()
planner = create_deep_agent(
    model=init_chat_model(st.planner_model, **st.model_client_kwargs),
    system_prompt=pr.SYSTEM_PROMPT,
    tools=[search, fetch_url, run_query, read_changes],
    response_format=ToolStrategy(Plan),
    checkpointer=memory,
    # Without a backend the file tools work on agent state, not the real folder.
    backend=_planner_backend,
    state_schema=PlannerState,
    middleware=[
        *planner_middlewares(),
        restricted_filesystem_middleware(
            _planner_backend, tools=PLANNER_FILESYSTEM_TOOLS
        ),
    ],
)