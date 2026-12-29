"""The static graph's conditional routing and its log context helper."""

from __future__ import annotations

from typing import Any

from .log import logger
from .state import StaticState, run_id_of


def _route_after_node(
    state: StaticState, *, max_attempts: int, next_node: str = "build"
) -> str:
    """Continue to ``next_node`` on success, else retry or finalize.

    A failed phase short-circuits the chain: the remaining phases of this attempt
    would only work on artifacts it never produced.
    """
    if not state.get("error"):
        logger.info("routing to %s", next_node, extra=_context(state))
        return next_node
    return _retry_or_finalize(state, max_attempts)


def _route_after_judge(state: StaticState, *, max_attempts: int) -> str:
    """Finalize on a passing verdict, otherwise retry until the budget is spent."""
    verdict = state.get("verdict") or {}
    if verdict.get("passed"):
        logger.info("routing to finalize", extra=_context(state))
        return "finalize"
    return _retry_or_finalize(state, max_attempts)


def _retry_or_finalize(state: StaticState, max_attempts: int) -> str:
    """Another attempt when the budget allows one, else finalize with the error kept."""
    if state["attempt"] < max_attempts:
        logger.info("routing to retry", extra=_context(state))
        return "retry"
    logger.info("routing to finalize", extra=_context(state))
    return "finalize"


def _context(state: StaticState) -> dict[str, Any]:
    """The run id and attempt a log line should carry, when known.

    :func:`run_id_of` prefers a configured thread id, so a direct routing-helper
    call inside a configured run still logs that id. A state that carries no run
    id of its own (outside any run) falls back to ``-`` instead of raising.
    """
    try:
        run_id = run_id_of(state)
    except KeyError:
        run_id = "-"
    return {"run_id": run_id or "-", "attempt": state.get("attempt", "-")}
