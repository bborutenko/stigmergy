"""Middleware and state for the Planner agent.

The planner uses the same workspace change capture as the workers, plus a
``previous_changes`` input carrying the earlier attempt's change log. The log
is not pasted into the prompt: the planner pulls it on demand with the
``read_changes`` tool when it needs to see what the previous attempt did.
"""

from __future__ import annotations

from typing import NotRequired

from middlewares import ChangesState, workspace_middlewares


class PlannerState(ChangesState):
    """Planner state: workspace changes plus the prior attempt's change log."""

    previous_changes: NotRequired[list[dict]]


def planner_middlewares() -> list:
    """The planner's middleware stack, same capture/cache as the workers."""
    return workspace_middlewares()
