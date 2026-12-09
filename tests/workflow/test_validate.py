"""Structural validation: END liveness may be reached indirectly, not just directly."""

from __future__ import annotations

from contracts import (
    GraphManifest,
    NodeBudget,
    NodeManifest,
    NodeResult,
    RouteManifest,
)
from workflow import END, ErrorCode, validate_manifest


def _node(node_id: str, task_id: str, budget: NodeBudget) -> NodeManifest:
    return NodeManifest(
        id=node_id,
        task_id=task_id,
        skills=["read_file"],
        instructions=f"do {node_id}",
        output_schema=NodeResult.model_json_schema(),
        budget=budget,
    )


def _manifest(
    *,
    entry: str,
    nodes: list[NodeManifest],
    routes: list[RouteManifest],
    budget: NodeBudget,
) -> GraphManifest:
    return GraphManifest(
        schema_version=1,
        compiler_version="1",
        plan_sha256="0" * 64,
        entry=entry,
        nodes=nodes,
        routes=routes,
        budget=budget,
    )


def test_end_reached_only_through_an_intermediate_node_is_accepted(
    make_plan, node_budget
) -> None:
    plan = make_plan(2)
    budget = node_budget()
    manifest = _manifest(
        entry="a",
        nodes=[_node("a", "1", budget), _node("b", "2", budget)],
        routes=[
            # `a` cannot go straight to END; its only way out is through `b`.
            RouteManifest(src="a", targets=["b"], max_iterations=1, on_exhausted=END),
            RouteManifest(src="b", targets=[END], max_iterations=1, on_exhausted=END),
        ],
        budget=budget,
    )

    assert validate_manifest(manifest, plan) == []


def test_a_true_dead_end_is_still_rejected(make_plan, node_budget) -> None:
    plan = make_plan(2)
    budget = node_budget()
    manifest = _manifest(
        entry="a",
        nodes=[_node("a", "1", budget), _node("b", "2", budget)],
        routes=[
            RouteManifest(src="a", targets=["b"], max_iterations=1, on_exhausted=END),
            # `b` loops on itself and its fallback also points at itself: no path
            # from `b` ever reaches END.
            RouteManifest(src="b", targets=["b"], max_iterations=1, on_exhausted="b"),
        ],
        budget=budget,
    )

    diagnostics = validate_manifest(manifest, plan)

    dead_ends = {
        diagnostic.node_id
        for diagnostic in diagnostics
        if diagnostic.code == ErrorCode.E_DEAD_END.value
    }
    assert "b" in dead_ends
