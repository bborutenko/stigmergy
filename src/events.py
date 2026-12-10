"""Semantic progress events for the TUI.

A graph node reports what it is doing as one small, JSON-shaped event per
transition: which phase or dynamic node, whether it started, finished or failed,
and a short detail. The payload is deliberately narrow — the TUI renders these
four fields and nothing else.

This module is the only place that knows how an event reaches the UI: it
serialises the model and hands it to LangGraph's custom stream writer. Outside a
graph run there is no writer, so every helper is a documented no-op; the same
call sites therefore work in a plain unit test.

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
    """Send ``event`` to the current graph's custom stream.

    A no-op outside a graph run: there is no stream writer to send to, and
    raising there would make every plain unit call of a node fail.
    """
    writer = _writer()
    if writer is None:
        return
    writer(event.model_dump(mode="json"))


def sink() -> EventSink:
    """Return a reusable sink bound to the stream writer current *now*.

    Call this inside a static-graph node and pass the result into a nested
    graph (``run_graph``): the nested graph's own writer is scoped to its
    namespace and is dropped by the parent stream, while the captured writer
    still writes to the parent's custom stream. Outside a graph run the sink
    drops every event, like :func:`emit`.
    """
    writer = _writer()
    if writer is None:
        return _drop

    def send(event: GraphEvent) -> None:
        """Forward ``event`` to the writer captured by :func:`sink`."""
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


def _writer() -> Callable[[Any], None] | None:
    """The current custom stream writer, or ``None`` outside a graph run."""
    try:
        return get_stream_writer()
    except RuntimeError:
        # get_stream_writer() reads the run context; there is none here.
        return None


def _drop(event: GraphEvent) -> None:
    """Discard an event: the sink was created outside a graph run."""
