"""The compiled graph manifest the builder produces and the sandbox runs.

The manifest is data only: a list of nodes, a list of routes out of each node,
and a deterministic budget. The sandbox never reads the plan itself; it reads
this manifest, which pins the plan by hash.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from .nodes import NodeBudget, NodeManifest


class RouteManifest(BaseModel):
    """What one node may choose as its next node."""

    src: str = Field(description="Id of the node this route leaves from.")
    targets: list[str] = Field(
        description=(
            "Node ids the node may choose as `next_node`, or \"END\". Each target "
            "is either a node id in the manifest or the literal \"END\"."
        )
    )
    max_iterations: int = Field(
        ge=1,
        description=(
            "How many times a back-edge target may be chosen before the route is "
            "exhausted. 1 for a route with no back-edges."
        ),
    )
    on_exhausted: str = Field(
        description=(
            "Where the run continues once `max_iterations` is used up: a node id "
            "or \"END\"."
        )
    )


class GraphManifest(BaseModel):
    """The compiled dynamic graph: nodes, deterministic routes, and a run budget."""

    schema_version: int = Field(
        description="Version of this manifest shape; bumped on any breaking change."
    )
    compiler_version: str = Field(
        description="Version of the compiler that produced the manifest."
    )
    plan_sha256: str = Field(
        description="SHA-256 of the plan this manifest was compiled from."
    )
    entry: str = Field(
        description="Id of the node the run starts at."
    )
    nodes: list[NodeManifest] = Field(
        description="Every node in the graph."
    )
    routes: list[RouteManifest] = Field(
        description="One route per node, keyed by `src`."
    )
    budget: NodeBudget = Field(
        description="Run budget: the sum of the node budgets."
    )
