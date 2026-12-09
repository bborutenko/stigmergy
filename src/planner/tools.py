"""Planner-only tools.

The generic tools (``search``, ``fetch_url``, ``run_query``) live in
``src/tools.py`` and are shared with the General template. ``ask_human`` stays
here because pausing the graph to talk to the human is a planner capability:
a General instance executes one node and never asks questions.
"""

from __future__ import annotations

from langchain.tools import tool
from langgraph.types import interrupt


# Clarification tool. `interrupt()` pauses the whole graph and surfaces the
# question to the human; the run resumes with Command(resume=<answer>).
# Requires a checkpointer (MemorySaver in agents.py) to work.
@tool
def ask_human(question: str) -> str:
    """Ask the human a clarifying question and wait for their answer.

    The graph pauses (langgraph interrupt) until a human supplies a reply via
    Command(resume=...). Use this when the task is underspecified and the
    answer would materially change the plan.

    Args:
        question: The question to ask, phrased for a human reader.
    """
    return interrupt(question)
