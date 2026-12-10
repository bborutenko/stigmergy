"""Semantic progress events: safe outside a run, forwarded inside one."""

from __future__ import annotations

import logging
from typing import Any, TypedDict

import pytest
from langgraph.graph import END, StateGraph
from pydantic import ValidationError

import events
from events import GraphEvent


class _State(TypedDict, total=False):
    pass


def _run_node(fn) -> list[Any]:
    """Run ``fn`` as the only node of a graph and collect its custom stream."""

    class _Node:
        def __call__(self, state: _State) -> dict[str, Any]:
            fn()
            return {}

    graph: StateGraph = StateGraph(_State)
    graph.add_node("only", _Node())
    graph.set_entry_point("only")
    graph.add_edge("only", END)
    compiled = graph.compile()
    return list(compiled.stream({}, stream_mode="custom"))


# ----- outside a graph -----


def test_emit_outside_a_graph_is_a_no_op() -> None:
    # No run context, no stream: emitting must simply do nothing.
    events.emit(GraphEvent(kind="phase", name="plan", status="started"))


def test_phase_outside_a_graph_is_a_no_op() -> None:
    events.phase("plan", "started", detail="attempt 1")
    events.phase("build", "finished")
    events.phase("judge", "failed", detail="boom")


def test_node_outside_a_graph_is_a_no_op() -> None:
    events.node("a", "started", detail="1")
    events.node("a", "finished")


def test_sink_outside_a_graph_returns_a_callable_that_discards() -> None:
    send = events.sink()

    assert callable(send)
    # Must accept any event and drop it without raising.
    send(events.event("phase", "plan", "started"))
    send(events.event("node", "a", "failed", detail="1"))


# ----- inside a graph -----


def test_emit_inside_a_graph_reaches_the_custom_stream() -> None:
    emitted = _run_node(lambda: events.phase("plan", "started", "attempt 1"))

    assert emitted == [
        {"kind": "phase", "name": "plan", "status": "started", "detail": "attempt 1"}
    ]


def test_sink_captured_inside_a_graph_forwards_through_the_captured_writer() -> None:
    def emit_via_sink() -> None:
        send = events.sink()
        send(events.event("node", "a", "finished", detail="1"))

    emitted = _run_node(emit_via_sink)

    assert emitted == [
        {"kind": "node", "name": "a", "status": "finished", "detail": "1"}
    ]


# ----- the event model -----


def test_graph_event_detail_defaults_to_empty() -> None:
    event = GraphEvent(kind="phase", name="plan", status="started")

    assert event.detail == ""


def test_graph_event_accepts_every_declared_kind_and_status() -> None:
    for kind in ("phase", "node"):
        for status in ("started", "finished", "failed"):
            event = GraphEvent(kind=kind, name="x", status=status)
            assert event.kind == kind
            assert event.status == status


@pytest.mark.parametrize("kind", ["step", "", "PHASE", None])
def test_graph_event_rejects_an_unknown_kind(kind: object) -> None:
    with pytest.raises(ValidationError):
        GraphEvent(kind=kind, name="x", status="started")  # type: ignore[arg-type]


@pytest.mark.parametrize("status", ["running", "", "DONE", None])
def test_graph_event_rejects_an_unknown_status(status: object) -> None:
    with pytest.raises(ValidationError):
        GraphEvent(kind="phase", name="x", status=status)  # type: ignore[arg-type]


def test_graph_event_requires_a_name() -> None:
    with pytest.raises(ValidationError):
        GraphEvent(kind="phase", status="started")  # type: ignore[call-arg]


# ----- the log line each event produces -----


def test_emit_outside_a_graph_logs_the_event_once(capture_logs) -> None:
    with capture_logs("stigmergy.events") as records:
        # No writer: the call is still recorded in the application log.
        events.emit(
            GraphEvent(kind="phase", name="plan", status="started", detail="attempt 1")
        )

    (record,) = records
    assert record.levelno == logging.INFO
    assert record.getMessage() == "phase plan started (attempt 1)"


def test_emit_inside_a_graph_logs_once_and_forwards_the_same_payload(
    capture_logs,
) -> None:
    with capture_logs("stigmergy.events") as records:
        emitted = _run_node(
            lambda: events.phase("plan", "started", detail="attempt 1")
        )

    assert emitted == [
        {"kind": "phase", "name": "plan", "status": "started", "detail": "attempt 1"}
    ]
    assert len(records) == 1
    assert records[0].getMessage() == "phase plan started (attempt 1)"


def test_phase_and_node_each_log_exactly_once(capture_logs) -> None:
    with capture_logs("stigmergy.events") as records:
        events.phase("build", "finished")
        events.node("task-1", "started", detail="1")

    assert [record.getMessage() for record in records] == [
        "phase build finished",
        "node task-1 started (1)",
    ]


def test_sink_send_logs_once_and_forwards_the_same_payload(capture_logs) -> None:
    def send_via_sink() -> None:
        send = events.sink()
        send(events.event("node", "a", "finished", detail="1"))

    with capture_logs("stigmergy.events") as records:
        emitted = _run_node(send_via_sink)

    assert emitted == [
        {"kind": "node", "name": "a", "status": "finished", "detail": "1"}
    ]
    assert len(records) == 1
    assert records[0].getMessage() == "node a finished (1)"


def test_sink_outside_a_graph_logs_each_event_once_without_a_writer(
    capture_logs,
) -> None:
    send = events.sink()

    with capture_logs("stigmergy.events") as records:
        send(events.event("phase", "plan", "started"))
        send(events.event("phase", "plan", "finished"))
        send(events.event("node", "a", "failed", detail="boom"))

    # One record per send: the drop path logs directly instead of going through
    # emit, so a missing writer never produces a second log line.
    assert [record.getMessage() for record in records] == [
        "phase plan started",
        "phase plan finished",
        "node a failed (boom)",
    ]
    assert [record.levelno for record in records] == [
        logging.INFO,
        logging.INFO,
        logging.WARNING,
    ]
    assert records[2].exc_info is None
    assert records[2].exc_text is None


def test_a_failed_event_logs_one_warning_without_a_traceback(capture_logs) -> None:
    with capture_logs("stigmergy.events") as records:
        events.phase("judge", "failed", detail="boom")

    (record,) = records
    assert record.levelno == logging.WARNING
    assert record.getMessage() == "phase judge failed (boom)"
    # The traceback belongs to the handler that caught the exception, not here.
    assert record.exc_info is None
    assert record.exc_text is None


def test_started_and_finished_events_log_at_info(capture_logs) -> None:
    with capture_logs("stigmergy.events") as records:
        events.phase("plan", "started")
        events.phase("plan", "finished")

    assert [record.levelno for record in records] == [logging.INFO, logging.INFO]
