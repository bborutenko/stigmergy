"""The structured result every graph node returns.

A node's final answer is this object, not prose: the General agent is built with
``response_format=ToolStrategy(<JSON Schema of NodeResult>)``, so the model fills
these fields as a tool call and the sandbox routes on ``next_node``.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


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
