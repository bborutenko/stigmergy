"""Pure pydantic contracts shared by the planner, the builder, the sandbox and
the workflow authoring library.

Nothing here imports ``langchain``, ``langgraph``, ``deepagents``, ``settings``,
``planner`` or ``general``: the package is importable in a bare interpreter with
no API key and no ``.env``.
"""

from __future__ import annotations

from .build import BuildFailure, FailureReason
from .diagnostics import CheckResult, Diagnostic, Rung
from .envelope import GENERAL_ENVELOPE
from .graph import GraphManifest, NodeBudget, NodeManifest, RouteManifest
from .plans import Plan, Task
from .results import NodeResult
from .run import RunReport
from .serde import as_dict
from .verdict import (
    Discrepancy,
    DiscrepancyKind,
    TaskStatus,
    TaskVerdict,
    Verdict,
)

__all__ = [
    "as_dict",
    "BuildFailure",
    "CheckResult",
    "Diagnostic",
    "Discrepancy",
    "DiscrepancyKind",
    "FailureReason",
    "GENERAL_ENVELOPE",
    "GraphManifest",
    "NodeBudget",
    "NodeManifest",
    "NodeResult",
    "Plan",
    "RouteManifest",
    "Rung",
    "RunReport",
    "Task",
    "TaskStatus",
    "TaskVerdict",
    "Verdict",
]
