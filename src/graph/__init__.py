"""The static graph: the fixed plan → build → execute → judge backbone.

Public API::

    from graph import (
        StaticDeps,
        StaticState,
        build_default_graph,
        build_static_graph,
        default_deps,
        initial_state,
        initial_state_from_plan,
        run_id_of,
    )

``build_static_graph`` takes injected collaborators so a test can run the real
control flow with scripted agents; ``build_default_graph`` wires the production
planner, builder, judger and node factory. Exports are loaded lazily so
importing the ``graph`` package alone does not pull in LangGraph, pydantic, the
builder/judger packages, ``settings`` or an agent module.

The dynamic-graph runtime lives in :mod:`graph.dynamic`.
"""

from __future__ import annotations

from importlib import import_module

_EXPORTS = {
    "StaticDeps": ".deps",
    "StaticState": ".static",
    "build_default_graph": ".static",
    "build_static_graph": ".static",
    "default_deps": ".deps",
    "initial_state": ".static",
    "initial_state_from_plan": ".static",
    "run_id_of": ".static",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> object:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_name, __name__), name)
    globals()[name] = value
    return value
