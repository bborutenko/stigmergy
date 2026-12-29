"""The dynamic graph runtime: compile, route, run and prompt one manifest.

Public API::

    from graph.dynamic import (
        MAX_SOURCE_CHARS,
        FakeNodeFactory,
        GeneralNodeFactory,
        GraphState,
        NodeCallable,
        NodeFactory,
        NodeStep,
        RoutingError,
        build_node_prompt,
        check_authoring,
        check_compile,
        check_dry_run,
        check_source,
        check_structure,
        compile_manifest,
        initial_state,
        merge_outputs,
        pair_key,
        route_pending,
        run_graph,
        run_ladder,
        sum_counts,
    )

Importing this package pulls in LangGraph and pydantic, but not ``settings`` or
``general.agents``: no API key is required until a real ``GeneralNodeFactory``
is invoked.
"""

from __future__ import annotations

from .checks import (
    MAX_SOURCE_CHARS,
    check_authoring,
    check_compile,
    check_dry_run,
    check_source,
    check_structure,
    run_ladder,
)
from .compiler import (
    NodeStep,
    RoutingError,
    compile_manifest,
    initial_state,
    route_pending,
)
from .nodes import FakeNodeFactory, GeneralNodeFactory, NodeCallable, NodeFactory
from .prompts import build_node_prompt
from .run import run_graph
from .state import GraphState, merge_outputs, pair_key, sum_counts

__all__ = [
    "MAX_SOURCE_CHARS",
    "FakeNodeFactory",
    "GeneralNodeFactory",
    "GraphState",
    "NodeCallable",
    "NodeFactory",
    "NodeStep",
    "RoutingError",
    "build_node_prompt",
    "check_authoring",
    "check_compile",
    "check_dry_run",
    "check_source",
    "check_structure",
    "compile_manifest",
    "initial_state",
    "merge_outputs",
    "pair_key",
    "route_pending",
    "run_graph",
    "run_ladder",
    "sum_counts",
]
