"""The static graph: the fixed plan → build → execute → judge backbone.

Public API::

    from graph import (
        StaticDeps,
        StaticState,
        build_default_graph,
        build_static_graph,
        default_deps,
        initial_state,
    )

``build_static_graph`` takes injected collaborators so a test can run the real
control flow with scripted agents; ``build_default_graph`` wires the production
planner, builder, judger and node factory. Importing this package pulls in
LangGraph, pydantic and the builder/judger packages, but not ``settings`` or an
agent module: those are imported lazily by ``default_deps``.
"""

from __future__ import annotations

from .deps import StaticDeps, default_deps
from .static import (
    StaticState,
    build_default_graph,
    build_static_graph,
    initial_state,
    run_id_of,
)

__all__ = [
    "StaticDeps",
    "StaticState",
    "build_default_graph",
    "build_static_graph",
    "default_deps",
    "initial_state",
    "run_id_of",
]
