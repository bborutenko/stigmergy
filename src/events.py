"""Semantic progress events for the TUI.

A graph node reports what it is doing as one small, JSON-shaped event per
transition: which phase or dynamic node, whether it started, finished or failed,
and a short detail. The payload is deliberately narrow — the TUI renders these
four fields and nothing else.

This module is the only place that knows how an event reaches the UI: it
serialises the model and hands it to LangGraph's custom stream writer. Outside a
graph run there is no writer, so the UI write is skipped, but the event is still
logged; the same call sites therefore work in a plain unit test.

A nested graph runs as its own LangGraph, so its writer targets its own stream
namespace and the parent's ``stream_mode="custom"`` never sees what it emits.
:func:`sink` snapshots the *current* writer into a reusable callable, which the
caller passes into the nested run so its progress still reaches the UI.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from langgraph.config import get_stream_writer
from pydantic import BaseModel, Field

from config.logging import get_logger

logger = get_logger(__name__)

EventKind = Literal["phase", "node"]
EventStatus = Literal["started", "finished", "failed"]

EventSink = Callable[["GraphEvent"], None]
"""Anything that accepts one event; the default is :func:`emit`."""


class GraphEvent(BaseModel):
    """One progress event: what is happening, and how it is going."""

    kind: EventKind = Field(
        description=(
            "'phase' for one of the fixed static-graph phases "
            "(plan, build, execute, judge); 'node' for one dynamic graph node."
        )
    )
    name: str = Field(
        description=(
            "Phase name, or the id of the dynamic node the event is about."
        )
    )
    status: EventStatus = Field(
        description="Lifecycle of this phase or node: started, finished or failed."
    )
    detail: str = Field(
        default="",
        description=(
            "For a node event the plan task id it executes; for a phase event a "
            "short note (usually the attempt number). Empty when there is none."
        ),
    )


def emit(event: GraphEvent) -> None:
    """Log ``event`` and send it to the current graph's custom stream.

    Outside a graph run there is no stream writer to send to, and raising there
    would make every plain unit call of a node fail. The UI write is skipped in
    that case, but the event is still logged.
    """
    _log_event(event)
    writer = _writer()
    if writer is None:
        return
    writer(event.model_dump(mode="json"))


def sink() -> EventSink:
    """Return a reusable sink bound to the stream writer current *now*.

    Call this inside a static-graph node and pass the result into a nested
    graph (``run_graph``): the nested graph's own writer is scoped to its
    namespace and is dropped by the parent stream, while the captured writer
    still writes to the parent's custom stream. Outside a graph run the returned
    sink skips the UI write, like :func:`emit`, but still logs each event.
    """
    writer = _writer()
    if writer is None:
        return _drop

    def send(event: GraphEvent) -> None:
        """Forward ``event`` to the writer captured by :func:`sink`."""
        # ``sink`` bypasses emit, so this path logs its own event exactly once.
        _log_event(event)
        writer(event.model_dump(mode="json"))

    return send


def phase(name: str, status: EventStatus, detail: str = "") -> None:
    """Emit a phase event for one of the static graph's fixed phases."""
    emit(GraphEvent(kind="phase", name=name, status=status, detail=detail))


def node(name: str, status: EventStatus, detail: str = "") -> None:
    """Emit an event for one node of the dynamic graph."""
    emit(GraphEvent(kind="node", name=name, status=status, detail=detail))


def event(kind: EventKind, name: str, status: EventStatus, detail: str = "") -> GraphEvent:
    """Build an event without emitting it, for a caller that owns its sink."""
    return GraphEvent(kind=kind, name=name, status=status, detail=detail)


def _log_event(event: GraphEvent) -> None:
    """Write one progress event to the application log.

    ``started`` and ``finished`` are routine INFO lines; a ``failed`` event is a
    WARNING, and it deliberately carries no traceback — the failure's cause is
    logged where the exception was handled. The detail is the event's own short
    field, never a prompt or a payload.
    """
    detail = f" ({event.detail})" if event.detail else ""
    message = "%s %s %s%s"
    args = (event.kind, event.name, event.status, detail)
    if event.status == "failed":
        logger.warning(message, *args)
    else:
        logger.info(message, *args)


def _writer() -> Callable[[Any], None] | None:
    """The current custom stream writer, or ``None`` outside a graph run."""
    try:
        return get_stream_writer()
    except RuntimeError:
        # get_stream_writer() reads the run context; there is none here.
        return None


def _drop(event: GraphEvent) -> None:
    """Log an event and skip its UI write: the sink was created outside a run.

    There is no writer to hand it to, but the event must be logged exactly once
    just like :func:`emit`; this is not a second path for an event that already
    went through ``emit``.
    """
    _log_event(event)
