"""The compiler: retry loops, back-edge accounting, routing and fan-in."""

from __future__ import annotations

from typing import Any

import pytest

from graph.dynamic import (
    FakeNodeFactory,
    RoutingError,
    check_dry_run,
    compile_manifest,
    initial_state,
)
from graph.dynamic.compiler import NodeStep, route_pending
from workflow import END


def _retry_manifest(build_manifest, sample_plan, *, write_iterations: int = 1):
    return build_manifest(
        sample_plan,
        [
            {"id": "write", "task_id": "1"},
            {"id": "review", "task_id": "2"},
        ],
        {
            "write": {"targets": ["review"], "max_iterations": write_iterations},
            "review": {
                "targets": ["write", "END"],
                "max_iterations": 1,
                "on_exhausted": "END",
            },
        },
        entry="write",
    )


def _invoke(manifest, plan, factory, *, limit: int = 20) -> dict[str, Any]:
    compiled = compile_manifest(manifest, plan, factory, recursion_limit=limit)
    return compiled.invoke(initial_state())


def _node_step(manifest, plan, node_id, invoke, *, back_targets=frozenset()):
    """Build the real ``NodeStep`` for one manifest node, outside LangGraph."""
    node = next(node for node in manifest.nodes if node.id == node_id)
    task = next(task for task in plan.tasks if task.id == node.task_id)
    route = next(route for route in manifest.routes if route.src == node_id)
    return NodeStep(
        node=node,
        task=task,
        route=route,
        invoke=invoke,
        back_targets=back_targets,
    )


def test_route_pending_follows_the_last_selected_target() -> None:
    state = initial_state()
    state["pending_next"] = "review"

    assert route_pending(state) == "review"


def test_node_step_returns_the_state_delta_for_a_valid_forward_target(
    build_manifest, sample_plan, make_result
) -> None:
    manifest = _retry_manifest(build_manifest, sample_plan)
    result = make_result("review", summary="draft")
    step = _node_step(manifest, sample_plan, "write", lambda prompt: result)

    delta = step(initial_state())

    assert delta["node_outputs"] == {"write": result}
    assert delta["route_counts"] == {}
    assert delta["pending_next"] == "review"
    assert delta["trace"] == ["write"]


def test_node_step_rejects_a_target_outside_the_route(
    build_manifest, sample_plan, make_result
) -> None:
    manifest = _retry_manifest(build_manifest, sample_plan)
    # write may only route to review; END is not one of its targets.
    step = _node_step(
        manifest, sample_plan, "write", lambda prompt: make_result(END)
    )

    with pytest.raises(RoutingError) as excinfo:
        step(initial_state())

    assert excinfo.value.node_id == "write"
    assert excinfo.value.target == END


_called_probes = [
    pytest.param(lambda prompt: {"summary": "no next"}, id="missing"),
    pytest.param(lambda prompt: {"summary": "empty", "next_node": ""}, id="empty"),
    pytest.param(lambda prompt: {"summary": "int", "next_node": 5}, id="non-string"),
]


@pytest.mark.parametrize("invoke", _called_probes)
def test_node_step_rejects_a_missing_empty_or_non_string_next_node(
    build_manifest, sample_plan, invoke
) -> None:
    manifest = _retry_manifest(build_manifest, sample_plan)
    step = _node_step(manifest, sample_plan, "write", invoke)

    with pytest.raises(RoutingError) as excinfo:
        step(initial_state())

    assert excinfo.value.node_id == "write"


def test_node_step_falls_back_to_on_exhausted_without_counting_the_edge(
    build_manifest, sample_plan, make_result
) -> None:
    manifest = _retry_manifest(build_manifest, sample_plan, write_iterations=1)
    step = _node_step(
        manifest,
        sample_plan,
        "review",
        lambda prompt: make_result("write"),
        back_targets=frozenset({"write"}),
    )
    # The cap for review's back edge is 1 and it is already spent.
    state = initial_state()
    state["route_counts"] = {"review->write": 1}

    delta = step(state)

    assert delta["pending_next"] == END
    # The transition that was refused must not be counted.
    assert delta["route_counts"] == {}
    assert delta["trace"] == ["review"]


def test_node_step_counts_a_back_edge_that_is_still_within_the_cap(
    build_manifest, sample_plan, make_result
) -> None:
    manifest = _retry_manifest(build_manifest, sample_plan, write_iterations=1)
    step = _node_step(
        manifest,
        sample_plan,
        "review",
        lambda prompt: make_result("write"),
        back_targets=frozenset({"write"}),
    )

    delta = step(initial_state())

    assert delta["pending_next"] == "write"
    assert delta["route_counts"] == {"review->write": 1}


def test_retry_loop_runs_until_the_check_passes(
    build_manifest, sample_plan, make_result
) -> None:
    manifest = _retry_manifest(build_manifest, sample_plan)
    factory = FakeNodeFactory(
        {
            "write": [make_result("review", summary="draft")],
            "review": [
                make_result("write", summary="failed", problem="fix the draft"),
                make_result("END", summary="passed"),
            ],
        }
    )

    state = _invoke(manifest, sample_plan, factory)

    assert state["trace"] == ["write", "review", "write", "review"]
    assert state["route_counts"] == {"review->write": 1}


def test_retry_loop_stops_at_exhaustion(
    build_manifest, sample_plan, make_result
) -> None:
    manifest = _retry_manifest(build_manifest, sample_plan)
    factory = FakeNodeFactory(
        {
            "write": [make_result("review", summary="draft")],
            "review": [make_result("write", summary="failed", problem="still bad")],
        }
    )

    state = _invoke(manifest, sample_plan, factory)

    assert state["trace"] == ["write", "review", "write", "review"]
    assert state["route_counts"] == {"review->write": 1}
    assert state["pending_next"] == "END"


def test_forward_edge_does_not_consume_back_edge_budget(
    build_manifest, sample_plan, make_result
) -> None:
    manifest = _retry_manifest(build_manifest, sample_plan, write_iterations=1)
    factory = FakeNodeFactory(
        {
            "write": [make_result("review", summary="draft")],
            "review": [make_result("write", summary="failed", problem="redo")],
        }
    )

    state = _invoke(manifest, sample_plan, factory)

    # write -> review is a tree edge, not a back edge, so it is never counted.
    assert "write->review" not in state["route_counts"]
    assert state["route_counts"] == {"review->write": 1}


def test_undeclared_next_node_raises_routing_error(
    build_manifest, sample_plan, make_result
) -> None:
    manifest = build_manifest(
        sample_plan,
        [
            {"id": "write", "task_id": "1"},
            {"id": "review", "task_id": "2"},
        ],
        {
            "write": {"targets": ["review"]},
            "review": {"targets": ["END"]},
        },
        entry="write",
    )
    factory = FakeNodeFactory(
        {
            "write": [make_result("nowhere")],
            "review": [make_result("END")],
        }
    )

    with pytest.raises(RoutingError) as excinfo:
        _invoke(manifest, sample_plan, factory)

    assert excinfo.value.node_id == "write"
    assert excinfo.value.target == "nowhere"


def test_dry_run_reports_routing_error(
    build_manifest, sample_plan, make_result
) -> None:
    manifest = build_manifest(
        sample_plan,
        [
            {"id": "write", "task_id": "1"},
            {"id": "review", "task_id": "2"},
        ],
        {
            "write": {"targets": ["review"]},
            "review": {"targets": ["END"]},
        },
        entry="write",
    )
    factory = FakeNodeFactory(
        {
            "write": [make_result("nowhere")],
            "review": [make_result("END")],
        }
    )

    result = check_dry_run(manifest, sample_plan, factory, max_steps=10)

    assert result.ok is False
    assert result.manifest is None
    assert result.trace == []
    assert [diagnostic.code for diagnostic in result.diagnostics] == ["E_ROUTING"]


def test_on_event_reports_started_and_finished_for_each_node(
    build_manifest, sample_plan, make_result
) -> None:
    manifest = _retry_manifest(build_manifest, sample_plan)
    factory = FakeNodeFactory(
        {
            "write": [make_result("review", summary="draft")],
            "review": [make_result("END", summary="passed")],
        }
    )
    progress: list[Any] = []

    compiled = compile_manifest(
        manifest, sample_plan, factory, recursion_limit=20, on_event=progress.append
    )
    compiled.invoke(initial_state())

    assert [(event.kind, event.name, event.status, event.detail) for event in progress] == [
        ("node", "write", "started", "1"),
        ("node", "write", "finished", "1"),
        ("node", "review", "started", "2"),
        ("node", "review", "finished", "2"),
    ]


def test_on_event_reports_a_failed_node_before_the_routing_error_escapes(
    build_manifest, sample_plan, make_result
) -> None:
    manifest = _retry_manifest(build_manifest, sample_plan)
    factory = FakeNodeFactory({"write": [make_result("nowhere")]})
    progress: list[Any] = []

    compiled = compile_manifest(
        manifest, sample_plan, factory, recursion_limit=20, on_event=progress.append
    )
    with pytest.raises(RoutingError):
        compiled.invoke(initial_state())

    assert [(event.name, event.status) for event in progress] == [
        ("write", "started"),
        ("write", "failed"),
    ]


def test_fan_in_runs_once_and_hand_off_has_both_predecessors(
    build_manifest, make_plan, make_result
) -> None:
    plan = make_plan(4)
    manifest = build_manifest(
        plan,
        [
            {"id": "a", "task_id": "1"},
            {"id": "b", "task_id": "2"},
            {"id": "c", "task_id": "3"},
            {"id": "join", "task_id": "4"},
        ],
        {
            "a": {"targets": ["b"]},
            "b": {"targets": ["c", "join"]},
            "c": {"targets": ["join"]},
            "join": {"targets": ["END"]},
        },
        entry="a",
    )
    factory = FakeNodeFactory(
        {
            "a": [make_result("b", summary="summary-from-a")],
            "b": [make_result("c", summary="summary-from-b")],
            "c": [make_result("join", summary="summary-from-c")],
            "join": [make_result("END", summary="joined")],
        }
    )

    state = _invoke(manifest, plan, factory)

    assert state["trace"] == ["a", "b", "c", "join"]
    assert state["trace"].count("join") == 1
    join_prompt = next(prompt for node_id, prompt in factory.calls if node_id == "join")
    assert "summary-from-b" in join_prompt
    assert "summary-from-c" in join_prompt
