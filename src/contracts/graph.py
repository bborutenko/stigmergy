"""The compiled graph manifest the builder produces and the sandbox runs.

The manifest is data only: a list of nodes, a list of routes out of each node,
and a deterministic budget. The sandbox never reads the plan itself; it reads
this manifest, which pins the plan by hash.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class NodeBudget(BaseModel):
    """Caps for one node's execution."""

    max_steps: int = Field(
        ge=1,
        description="Maximum number of model/tool steps the node may take.",
    )
    max_input_tokens: int = Field(
        ge=1,
        description="Maximum input tokens the node may spend across the run.",
    )
    max_output_tokens: int = Field(
        ge=1,
        description="Maximum output tokens the node may spend across the run.",
    )


class NodeManifest(BaseModel):
    """One node of the compiled dynamic graph."""

    id: str = Field(
        description="Unique node id, referenced by `RouteManifest.src` and targets."
    )
    task_id: str = Field(
        description="Id of the `Plan` task this node executes."
    )
    agent: Literal["general"] = Field(
        default="general",
        description="Which agent template fills this node. Only 'general' exists today.",
    )
    skills: list[str] = Field(
        description=(
            "Tools granted to this node, a subset of the General envelope."
        )
    )
    instructions: str = Field(
        description="The node's own instructions, appended to the template policy."
    )
    output_schema: dict[str, Any] = Field(
        description=(
            "JSON Schema of the structured result this node must return: a "
            "NodeResult subclass, possibly extended with extra fields."
        )
    )
    budget: NodeBudget = Field(
        description="Caps for this node's execution."
    )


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
