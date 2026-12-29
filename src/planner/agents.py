from deepagents import (
    GeneralPurposeSubagentProfile,
    HarnessProfile,
    create_deep_agent,
    register_harness_profile,
)
from langchain.chat_models import init_chat_model
from langchain.agents.structured_output import ToolStrategy
from langgraph.checkpoint.memory import MemorySaver

from config.settings import st
from tools import fetch_url, run_query, search
from workspace import workspace_backend
from contracts import Plan

from . import prompts as pr
from .middlewares import PlannerState, planner_middlewares
from .tools import read_changes

# Trim the deepagents built-ins down to what a planner actually needs:
# no recursive file deletion, no shell execution, no subagent spawning.
# Registered under the provider key so it applies to every model on this provider.
register_harness_profile(
    st.API_PROVIDER,
    HarnessProfile(
        excluded_tools=frozenset({"delete", "execute"}),
        general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False),
    ),
)

memory = MemorySaver()

# create_deep_agent automatically adds the built-in filesystem tools
# (ls, read_file, write_file, edit_file, glob, grep — see the profile
# above for what is excluded), so the custom tools below only cover
# what those cannot do.
# The model is initialized explicitly so the API key from settings is passed
# through (pydantic-settings does not export .env into os.environ).
# The final answer is the typed `Plan` object (contracts/plans.py), not prose:
# ToolStrategy works with every provider (it is a tool call), whereas a provider
# strategy would depend on native JSON-schema support.
planner = create_deep_agent(
    model=init_chat_model(st.planner_model, api_key=st.API_KEY),
    system_prompt=pr.SYSTEM_PROMPT,
    tools=[search, fetch_url, run_query, read_changes],
    response_format=ToolStrategy(Plan),
    checkpointer=memory,
    # Without a backend the file tools work on agent state, not the real folder.
    backend=workspace_backend(),
    state_schema=PlannerState,
    middleware=planner_middlewares(),
)