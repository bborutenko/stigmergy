"""Diagnostics reported by the workflow authoring checks.

A check is a "rung" of the ladder from authored source up to a dry run. Every
rung returns the same shape, so the caller can show one list of problems and
stop at the first rung that fails.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field

from .graph import GraphManifest


class Rung(StrEnum):
    """The check ladder, from cheapest and most local to most end-to-end."""

    SOURCE = "source"
    AUTHOR = "author"
    STRUCTURE = "structure"
    COMPILE = "compile"
    DRY_RUN = "dry_run"


class Diagnostic(BaseModel):
    """One problem found by a rung."""

    code: str = Field(
        description="Stable machine-readable code, e.g. E_SYNTAX, E_IMPORT_DENIED, E_TASK_UNKNOWN."
    )
    message: str = Field(
        description="Human-readable explanation of the problem. At most 300 characters."
    )
    path: str | None = Field(
        default=None,
        description="File the problem is in, relative to the project root, when known.",
    )
    line: int | None = Field(
        default=None,
        description="1-based line in `path` the problem is on, when known.",
    )
    node_id: str | None = Field(
        default=None,
        description="Id of the graph node the problem belongs to, when known.",
    )
    task_id: str | None = Field(
        default=None,
        description="Id of the plan task the problem belongs to, when known.",
    )


class CheckResult(BaseModel):
    """The outcome of one rung."""

    rung: Rung = Field(description="Which rung produced this result.")
    ok: bool = Field(description="True when the rung found no problem.")
    diagnostics: list[Diagnostic] = Field(
        default_factory=list,
        description="Problems found by this rung; empty when `ok` is true.",
    )
    manifest: GraphManifest | None = Field(
        default=None,
        description="The compiled manifest, present only when compile or later succeeded.",
    )
    trace: list[str] = Field(
        default_factory=list,
        description="Visited node ids in order, produced by a dry run only.",
    )
    duration_ms: int = Field(
        default=0,
        description="Wall-clock time the rung took, in milliseconds.",
    )
