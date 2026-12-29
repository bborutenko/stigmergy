"""The static graph's state shape and the initial-state builders."""

from __future__ import annotations

from typing import Any, TypedDict
from uuid import uuid4

from langgraph.config import get_config

from contracts import Plan


class StaticState(TypedDict, total=False):
    """The state one static-graph run carries between phases.

    - ``goal`` — the free-form goal the planner decomposes.
    - ``context`` — optional extra caller-supplied context for the planner.
    - ``attempt`` — 1-based attempt number, advanced by the retry node.
    - ``run_id`` — run identifier, minted once per run.
    - ``plan`` / ``manifest`` / ``report`` / ``verdict`` — the JSON form of the
      latest artifact each phase produced, so the next phase and the router can
      read it without touching the store.
    - ``error`` — why the current attempt stopped early; empty while on track.
      It survives to ``finalize`` so a run that gave up reports why.
    - ``changes`` — workspace change records produced during the current
      attempt, accumulated across its phases.
    - ``previous_changes`` — the completed previous attempt's change records,
      handed to the planner on retry (not injected into its prompt).
    """

    goal: str
    context: str
    attempt: int
    run_id: str
    plan: dict[str, Any]
    manifest: dict[str, Any]
    report: dict[str, Any]
    verdict: dict[str, Any]
    error: str
    changes: list[dict[str, Any]]
    previous_changes: list[dict[str, Any]]


def initial_state(goal: str, context: str = "") -> StaticState:
    """The state a fresh run starts from: goal, optional context, attempt 1, run id."""
    return {
        "goal": goal,
        "context": context,
        "attempt": 1,
        "run_id": str(uuid4()),
    }


def initial_state_from_plan(plan: Plan) -> StaticState:
    """The state a build-start run starts from: the supplied plan, attempt 1, run id."""
    return {
        "goal": plan.description,
        "context": "",
        "attempt": 1,
        "run_id": str(uuid4()),
        "plan": plan.model_dump(mode="json"),
    }


def run_id_of(state: StaticState) -> str:
    """The run id for this invocation: the configured thread id, else the state's.

    When the caller passes a thread id in the LangGraph config it names the
    run, keeping it aligned with that caller-chosen id. A plain invocation (no
    config) falls back to the id :func:`initial_state` minted, which is stable
    across the retries because it travels in state.
    """
    try:
        config = get_config()
    except RuntimeError:
        return state["run_id"]
    thread_id = (config.get("configurable") or {}).get("thread_id")
    return str(thread_id) if thread_id else state["run_id"]
