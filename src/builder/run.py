"""Execute one accepted manifest and reduce the outcome to a ``RunReport``.

This is the execution phase's whole surface: it compiles the manifest with the
real node factory, runs it once from the dynamic graph's initial state, and
turns the result into one typed report. It never raises for a run that fails —
a routing error, a spent recursion limit or a node exception all become
``outcome="failed"`` with the error in ``summary``, so the static graph keeps
control and can retry.

Progress events for the dynamic nodes are emitted by ``NodeStep`` through the
``on_event`` sink. A nested graph's own stream writer is scoped to its
namespace, so the caller passes the writer it captured with ``events.sink()``.
"""

from __future__ import annotations

from typing import Any

from langgraph.errors import GraphRecursionError

from config.logging import get_logger
from contracts import GraphManifest, Plan, RunReport
from events import EventSink, emit

from .compiler import RoutingError, compile_manifest, initial_state
from .nodes import NodeFactory

logger = get_logger(__name__)


def run_graph(
    manifest: GraphManifest,
    plan: Plan,
    *,
    run_id: str,
    attempt: int,
    factory: NodeFactory,
    recursion_limit: int,
    on_event: EventSink = emit,
) -> RunReport:
    """Run ``manifest`` once and report what happened.

    ``run_id`` and ``attempt`` identify the artifact directory this run belongs
    to. ``factory`` supplies each node's callable, ``recursion_limit`` bounds the
    whole run, and ``on_event`` receives the per-node progress events. The
    returned report is total: it is produced for success and failure alike.
    """
    context = {"run_id": run_id, "attempt": attempt}
    logger.info("dynamic run started", extra=context)
    try:
        compiled = compile_manifest(
            manifest,
            plan,
            factory,
            recursion_limit=recursion_limit,
            on_event=on_event,
        )
        state = compiled.invoke(initial_state())
    except RoutingError as error:
        # A routing error is an expected failure with a JSON-shaped message, not
        # a bug: log it once as an ERROR, without a traceback.
        logger.error(
            "dynamic run routing error: %s", error, extra=context, exc_info=False
        )
        return _failed(run_id, attempt, f"routing error: {error}")
    except GraphRecursionError as error:
        logger.error(
            "dynamic run exceeded %s steps: %s",
            recursion_limit,
            error,
            extra=context,
            exc_info=False,
        )
        return _failed(
            run_id,
            attempt,
            f"the run exceeded {recursion_limit} steps: {error}",
        )
    except Exception as error:  # noqa: BLE001 - reported, not swallowed
        # A node's agent failed. The static graph must keep control, so the
        # exception becomes the report's summary instead of escaping the phase.
        # This is the one place its traceback is logged; ExecuteNode does not
        # repeat it.
        logger.exception("dynamic run node failure", extra=context)
        return _failed(run_id, attempt, f"node failure: {type(error).__name__}: {error}")

    trace = list(state.get("trace", []))
    outputs: dict[str, dict[str, Any]] = dict(state.get("node_outputs", {}))
    logger.info(
        "dynamic run completed after %s node(s)", len(trace), extra=context
    )
    return RunReport(
        run_id=run_id,
        attempt=attempt,
        outcome="completed",
        summary=_completed_summary(trace),
        trace=trace,
        node_outputs=outputs,
    )


def _failed(run_id: str, attempt: int, summary: str) -> RunReport:
    """A report for a run that stopped before reaching its end."""
    return RunReport(
        run_id=run_id,
        attempt=attempt,
        outcome="failed",
        summary=summary,
        trace=[],
        node_outputs={},
    )


def _completed_summary(trace: list[str]) -> str:
    """One line naming the nodes the run visited, in order."""
    if not trace:
        return "the run completed without visiting a node"
    return f"the run completed after {len(trace)} node(s): {', '.join(trace)}"
