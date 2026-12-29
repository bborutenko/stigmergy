"""Planner-only tools.

The shared tools live in :mod:`tools`; this module holds tools that only make
sense for the planner, such as reading the previous attempt's change log.
"""

from __future__ import annotations

from langchain.tools import ToolRuntime, tool

from workspace import DEFAULT_CHANGES_LIMIT, format_changes


@tool
def read_changes(
    runtime: ToolRuntime,
    path: str | None = None,
    offset: int = 0,
    limit: int = DEFAULT_CHANGES_LIMIT,
) -> str:
    """Read the file changes recorded during the previous attempt.

    On a retry the state carries ``previous_changes``: unified diffs of every
    successful write, edit and delete from the previous attempt. Use this tool
    to inspect those changes before producing the next plan. The log is not
    included in the prompt automatically, and large results are paged.

    Args:
        path: Optional file path to filter to one changed file.
        offset: Number of matching change records to skip (must be >= 0).
        limit: Maximum number of records to return (1..50; default 20).
    """
    records = runtime.state.get("previous_changes", [])
    if not isinstance(records, list):
        records = []
    return format_changes(
        records, path=path, offset=offset, limit=limit
    )
