"""What a run produces: the dynamic-graph report and the final run result.

``RunReport`` is the execution phase's observation, not a judgement: it says
which nodes ran, what each returned, and whether the run reached its end or
stopped on an error. The Judger decides whether that outcome satisfies the plan.

``RunResult`` is the result of one full stigmergy run: it is built from the
*last* attempt's records in the store — its plan, manifest, failure, report,
verdict and artifact names — so a failed final attempt never carries a previous
attempt's records.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from .build import BuildFailure
from .graph import GraphManifest
from .plans import Plan
from .verdict import Verdict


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


RunStatus = Literal["passed", "not_passed", "failed"]


class RunResult(BaseModel):
    """Outcome of one run: its identity, status, summary and last-attempt records."""

    run_id: str = Field(
        description="Unique identifier of this run under which its records are stored."
    )
    attempt: int = Field(
        ge=1,
        description="1-based number of the last attempt the run reached.",
    )
    status: RunStatus = Field(
        description=(
            "'passed' when the final verdict passed; 'not_passed' when the final "
            "verdict was reached with passed=false; 'failed' when a phase errored "
            "before a passing verdict was produced."
        )
    )
    passed: bool = Field(
        description="True only when the run finished with a passing verdict."
    )
    summary: str = Field(
        description=(
            "One or two sentences for the caller: the final verdict's summary, or "
            "the error that stopped the run."
        )
    )
    error: str = Field(
        default="",
        description=(
            "Why the run stopped before a passing verdict, when a phase errored; "
            "empty otherwise."
        )
    )
    plan: Plan | None = Field(
        default=None,
        description="The plan the last attempt was built from, if it produced one.",
    )
    manifest: GraphManifest | None = Field(
        default=None,
        description="The compiled graph manifest of the last attempt, if it was accepted.",
    )
    failure: BuildFailure | None = Field(
        default=None,
        description="Why the last attempt's build failed, if it failed to build.",
    )
    report: RunReport | None = Field(
        default=None,
        description="The last attempt's dynamic-graph run report, if it executed.",
    )
    verdict: Verdict | None = Field(
        default=None,
        description="The last attempt's Judger verdict, if the judger ran.",
    )
    artifacts: list[str] = Field(
        description=(
            "Names of the artifacts recorded in the store for the LAST attempt, "
            "sorted by name."
        ),
    )
