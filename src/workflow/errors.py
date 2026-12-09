"""Typed errors raised while authoring and validating a dynamic graph.

Every failure the authoring library can detect has a stable ``ErrorCode`` so the
builder, the sandbox and the TUI can react to a machine-readable value instead
of matching on message text. ``WorkflowError.to_diagnostic`` maps one error onto
the shared ``contracts.Diagnostic`` shape, which is what crosses the process
boundary from the launcher back to the parent.

This module imports nothing from ``langchain``, ``langgraph``, ``deepagents`` or
``settings``: it is imported by generated ``graph.py`` files running in a bare
interpreter.
"""

from __future__ import annotations

from enum import StrEnum

from contracts import Diagnostic

_MESSAGE_LIMIT = 300


class ErrorCode(StrEnum):
    """Every way authored graph code can be rejected."""

    E_ENTRYPOINT = "E_ENTRYPOINT"
    E_TASK_UNKNOWN = "E_TASK_UNKNOWN"
    E_TASK_UNCOVERED = "E_TASK_UNCOVERED"
    E_NODE_DUPLICATE = "E_NODE_DUPLICATE"
    E_ROUTE_UNKNOWN = "E_ROUTE_UNKNOWN"
    E_ROUTE_MISSING = "E_ROUTE_MISSING"
    E_ROUTE_DUPLICATE = "E_ROUTE_DUPLICATE"
    E_SKILL_DENIED = "E_SKILL_DENIED"
    E_SCHEMA_INVALID = "E_SCHEMA_INVALID"
    E_NO_ENTRY = "E_NO_ENTRY"
    E_UNREACHABLE = "E_UNREACHABLE"
    E_DEAD_END = "E_DEAD_END"
    E_EXHAUSTED_LOOP = "E_EXHAUSTED_LOOP"
    E_RUNTIME = "E_RUNTIME"
    E_TIMEOUT = "E_TIMEOUT"
    # Reported by the builder's verification ladder, not by Workflow.build.
    E_SYNTAX = "E_SYNTAX"
    E_SOURCE_TOO_LARGE = "E_SOURCE_TOO_LARGE"
    E_IMPORT_DENIED = "E_IMPORT_DENIED"
    E_COMPILE = "E_COMPILE"
    E_ROUTING = "E_ROUTING"
    E_RECURSION = "E_RECURSION"
    # Reported by the build session when diagnostics are asked for a rung that
    # has not run yet.
    E_NOT_CHECKED = "E_NOT_CHECKED"


class WorkflowError(Exception):
    """One authoring problem, carrying its code and the location it was found at."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        node_id: str | None = None,
        task_id: str | None = None,
        line: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.node_id = node_id
        self.task_id = task_id
        self.line = line

    def to_diagnostic(self, path: str = "graph.py") -> Diagnostic:
        """Map this error onto the shared diagnostic shape.

        ``Diagnostic.message`` is capped at 300 characters, so a very long
        message (a list of every legal task id, say) is truncated here rather
        than rejected downstream.
        """
        message = self.message
        if len(message) > _MESSAGE_LIMIT:
            message = message[: _MESSAGE_LIMIT - 1] + "…"
        return Diagnostic(
            code=str(self.code),
            message=message,
            path=path,
            line=self.line,
            node_id=self.node_id,
            task_id=self.task_id,
        )

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"
