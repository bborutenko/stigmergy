"""What the static graph needs, gathered into one injectable value.

The graph never imports an agent module, a settings value or a store path
itself: it receives them. That is what lets a test run the real graph with
scripted agents and a temporary artifact root, and it keeps the production
imports (which read settings and need an API key) inside ``default_deps``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from langgraph.graph.state import CompiledStateGraph

from builder.nodes import NodeFactory
from builder.session import BuildSession
from judger.session import JudgerSession
from storage import ArtifactStore


class BuilderFactory(Protocol):
    """Bind the Builder agent to one attempt's session."""

    def __call__(self, *, session: BuildSession) -> CompiledStateGraph: ...


class JudgerFactory(Protocol):
    """Bind the Judger agent to one attempt's session."""

    def __call__(self, *, session: JudgerSession) -> CompiledStateGraph: ...


@dataclass(frozen=True)
class StaticDeps:
    """The collaborators one static graph is built from.

    ``planner`` is the compiled planner graph. ``builder`` and ``judger`` are
    factories that bind the matching agent to one attempt's session.
    ``node_factory`` builds the callable behind each dynamic node, ``store``
    persists artifacts, ``max_attempts`` caps the plan/build/execute/judge loop,
    and ``recursion_limit`` bounds one dynamic-graph run.
    """

    planner: CompiledStateGraph
    builder: BuilderFactory
    judger: JudgerFactory
    node_factory: NodeFactory
    store: ArtifactStore
    max_attempts: int
    recursion_limit: int


def default_deps() -> StaticDeps:
    """Build the production collaborators.

    Every import here is lazy: ``planner.agents``, ``builder.agents``,
    ``judger.agents`` and ``settings`` all read configuration that needs an API
    key, so importing this module must not pull them in.
    """
    from builder.agents import build_builder_agent
    from builder.nodes import GeneralNodeFactory
    from judger.agents import build_judger_agent
    from planner.agents import planner
    from config.settings import st
    from workspace import artifacts_root

    return StaticDeps(
        planner=planner,
        builder=build_builder_agent,
        judger=build_judger_agent,
        node_factory=GeneralNodeFactory(),
        store=ArtifactStore(artifacts_root()),
        max_attempts=st.BUILD_MAX_ATTEMPTS,
        recursion_limit=st.GRAPH_RECURSION_LIMIT,
    )
