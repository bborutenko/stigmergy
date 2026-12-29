"""Node contracts of the compiled dynamic graph: manifest, budget and result.

``NodeManifest`` and ``NodeBudget`` describe a node before it runs: which task
it executes, what tools and schema it gets, and its execution caps.
``NodeResult`` is the structured result every graph node returns: the General
agent is built with ``response_format=ToolStrategy(<JSON Schema of NodeResult>)``,
so the model fills these fields as a tool call and the sandbox routes on
``next_node``.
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


class NodeResult(BaseModel):
    """What one node did and where the run goes next."""

    summary: str = Field(
        description=(
            "What this node actually did: the files it read or changed, the "
            "artifacts it produced, and anything the next node must know to "
            "continue. Written for the next agent, not for a human reader."
        )
    )
    next_node: str = Field(
        description=(
            "Id of the node that must run next, copied exactly from the ids the "
            "graph offers you. Use \"END\" when the work is finished and no "
            "further node is needed."
        )
    )
    reason: str = Field(
        description=(
            "Why that next node is the right one: what in this node's result or "
            "in the remaining work makes it the next step."
        )
    )
    problem: str | None = Field(
        default=None,
        description=(
            "Required when `next_node` sends the work back to a node that already "
            "ran: state the concrete defect that node must fix. Leave it null when "
            "`next_node` is a new node or \"END\"."
        ),
    )
