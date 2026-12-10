"""What one dynamic-graph run produced, as the static graph reports it.

The report is the execution phase's observation, not a judgement: it says which
nodes ran, what each returned, and whether the run reached its end or stopped on
an error. The Judger decides whether that outcome satisfies the plan.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class RunReport(BaseModel):
    """The outcome of one run of a compiled manifest."""

    run_id: str = Field(
        description="Id of the run this report belongs to, stable across attempts."
    )
    attempt: int = Field(
        ge=1,
        description="1-based attempt number within the run.",
    )
    outcome: Literal["completed", "failed"] = Field(
        description=(
            "'completed' when the graph ran to its end, 'failed' when it stopped "
            "on a routing error, a recursion limit or a node exception."
        )
    )
    summary: str = Field(
        description="One line on how the run ended, or why it did not."
    )
    trace: list[str] = Field(
        default_factory=list,
        description="Dynamic node ids in execution order; empty when nothing ran.",
    )
    node_outputs: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description="The structured result of every node that ran, keyed by node id.",
    )
