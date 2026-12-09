"""The workflow authoring library generated ``graph.py`` files import.

Imports nothing from ``langchain``, ``langgraph``, ``deepagents`` or ``settings``:
the package is usable in a bare interpreter with no API key, which is exactly how
the launcher executes authored code.

Public API::

    from workflow import END, NodeRef, NodeResult, Workflow, WorkflowError, validate_manifest
"""

from __future__ import annotations

from contracts import NodeResult

from .api import END, NodeRef, Workflow
from .errors import ErrorCode, WorkflowError
from .validate import validate_manifest

__all__ = [
    "END",
    "ErrorCode",
    "NodeRef",
    "NodeResult",
    "Workflow",
    "WorkflowError",
    "validate_manifest",
]
