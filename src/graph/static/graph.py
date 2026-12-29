"""The static graph's assembly: wire the phase nodes and conditional edges."""

from __future__ import annotations

from functools import partial
from typing import Literal

from langgraph.graph import END, StateGraph
from langgraph.graph.state import CompiledStateGraph

from ..deps import StaticDeps
from .nodes import (
    BuildNode,
    ExecuteNode,
    FinalizeNode,
    JudgeNode,
    PlanNode,
    RetryNode,
)
from .routing import _route_after_judge, _route_after_node
from .state import StaticState


def build_static_graph(
    deps: StaticDeps, *, start_phase: Literal["plan", "build"] = "plan"
) -> CompiledStateGraph:
    """Compile the fixed graph over ``deps``, without a checkpointer.

    ``start_phase="plan"`` enters at the planner and retries return to it.
    ``start_phase="build"`` enters at the builder with the plan already in state
    and retries return to the builder, which then receives previous-attempt
    feedback in its prompt. The compiled graph has no checkpointer (no interrupts
    to resume), so it can be reused for independent invocations.
    """
    graph: StateGraph = StateGraph(StaticState)
    graph.add_node("plan", PlanNode(deps))
    graph.add_node(
        "build", BuildNode(deps, include_feedback=start_phase == "build")
    )
    graph.add_node("execute", ExecuteNode(deps))
    graph.add_node("judge", JudgeNode(deps))
    graph.add_node("retry", RetryNode())
    graph.add_node("finalize", FinalizeNode(deps))

    graph.set_entry_point(start_phase)
    graph.add_conditional_edges(
        "plan",
        partial(_route_after_node, max_attempts=deps.max_attempts),
        {"build": "build", "retry": "retry", "finalize": "finalize"},
    )
    graph.add_conditional_edges(
        "build",
        partial(_route_after_node, max_attempts=deps.max_attempts, next_node="execute"),
        {"execute": "execute", "retry": "retry", "finalize": "finalize"},
    )
    graph.add_edge("execute", "judge")
    graph.add_conditional_edges(
        "judge",
        partial(_route_after_judge, max_attempts=deps.max_attempts),
        {"retry": "retry", "finalize": "finalize"},
    )
    graph.add_edge("retry", start_phase)
    graph.add_edge("finalize", END)

    return graph.compile()


def build_default_graph() -> CompiledStateGraph:
    """Compile the fixed graph over the production collaborators."""
    from ..deps import default_deps

    return build_static_graph(default_deps())
