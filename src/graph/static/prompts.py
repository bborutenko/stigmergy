"""The prompts the static graph sends to its planner, builder and judger."""

from __future__ import annotations

import json

from contracts import Plan

from .state import StaticState


def _plan_prompt(state: StaticState) -> str:
    """The planner's instruction: goal, optional context, previous problems."""
    prompt = (
        "Plan the work that completes this goal. The plan is executed by a "
        "generated multi-agent graph, so every task must be self-contained.\n\n"
        f"GOAL\n{state['goal']}"
    )
    context = state.get("context", "")
    if context:
        prompt += "\n\nADDITIONAL CONTEXT FROM THE CALLER\n" + context
    feedback = _feedback(state)
    if feedback:
        prompt += "\n\nWHAT THE PREVIOUS ATTEMPT GOT WRONG\n" + feedback
    return prompt


def _feedback(state: StaticState) -> str:
    """The error and verdict of the previous attempt, as plain text."""
    parts: list[str] = []
    error = state.get("error", "")
    if error:
        parts.append(f"The run reported: {error}")
    verdict = state.get("verdict")
    if verdict:
        parts.append(
            "The previous verdict was:\n"
            + json.dumps(verdict, indent=2, ensure_ascii=False)
        )
    return "\n\n".join(parts)


def _build_prompt(plan: Plan, feedback: str = "") -> str:
    """The builder's instruction for one attempt, with optional prior feedback."""
    prompt = (
        "Author graph.py for this plan, validate it through the check ladder, "
        "and accept it only when the dry run passes.\n\n"
        f"PLAN\n{plan.model_dump_json(indent=2)}"
    )
    if feedback:
        prompt += "\n\nWHAT THE PREVIOUS ATTEMPT GOT WRONG\n" + feedback
    return prompt


def _judge_prompt(attempt: int) -> str:
    """The judger's instruction for one attempt."""
    return (
        f"Judge attempt {attempt} against the plan. The plan and the attempt's "
        "artifacts are available through your tools; verify every task against "
        "the artifacts and return the typed Verdict."
    )
