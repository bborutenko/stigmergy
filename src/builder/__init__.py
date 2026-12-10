"""The Builder: author a graph, run the check ladder, and accept a manifest.

Public API::

    from builder import (
        BuildSession,
        FakeNodeFactory,
        build_tools,
        compile_manifest,
        run_graph,
        run_ladder,
    )

Importing this package pulls in LangGraph, pydantic, the sandbox and the
LangChain tool decorator, but not ``settings`` or ``general.agents``: no API key
is required until a real ``GeneralNodeFactory`` is invoked or the agent factory
``build_builder_agent`` is imported (it is exposed lazily for that reason).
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
from .compiler import RoutingError, compile_manifest, initial_state
from .nodes import FakeNodeFactory, GeneralNodeFactory, NodeCallable, NodeFactory
from .prompts import BUILDER_SYSTEM_PROMPT, build_node_prompt
from .run import run_graph
from .session import BuildSession, SessionStateError
from .state import GraphState, merge_outputs, pair_key, sum_counts
from .tools import build_tools

__all__ = [
    "BUILDER_SYSTEM_PROMPT",
    "BuildSession",
    "FakeNodeFactory",
    "GeneralNodeFactory",
    "GraphState",
    "MAX_SOURCE_CHARS",
    "NodeCallable",
    "NodeFactory",
    "RoutingError",
    "SessionStateError",
    "build_builder_agent",
    "build_node_prompt",
    "build_tools",
    "check_authoring",
    "check_compile",
    "check_dry_run",
    "check_source",
    "check_structure",
    "compile_manifest",
    "initial_state",
    "merge_outputs",
    "pair_key",
    "run_graph",
    "run_ladder",
    "sum_counts",
]


def __getattr__(name: str) -> object:
    # `agents` reads settings, which needs an API key. Importing it lazily keeps
    # `import builder` usable in a bare interpreter.
    if name == "build_builder_agent":
        from .agents import build_builder_agent

        return build_builder_agent
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
