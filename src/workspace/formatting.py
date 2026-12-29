"""Bounded text rendering of recorded changes for the planner's tool."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .changes import MAX_DIFF_CHARS

# How many change records ``format_changes`` returns by default per page and
# the hard cap callers may request. The rendered text is bounded too, so one
# page cannot flood the model with every diff in a large log.
DEFAULT_CHANGES_LIMIT = 20
MAX_CHANGES_LIMIT = 50
MAX_CHANGES_OUTPUT_CHARS = 40_000


def _same_path(left: str, right: str) -> bool:
    def normal(value: str) -> str:
        return value.lstrip("/")

    return normal(left) == normal(right)


def format_changes(
    records: Sequence[Mapping[str, Any]],
    *,
    path: str | None = None,
    offset: int = 0,
    limit: int = DEFAULT_CHANGES_LIMIT,
) -> str:
    """Render a bounded page of change records as text for the planner's tool.

    ``path`` filters to one file (leading slash ignored). ``offset`` must be a
    non-negative integer; ``limit`` must be a positive integer and is capped at
    :data:`MAX_CHANGES_LIMIT`. Rendering also stops at
    :data:`MAX_CHANGES_OUTPUT_CHARS`, so a page never grows past a modest size;
    a footer names the next offset when more records remain.
    """
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset must be a non-negative integer")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be a positive integer")
    limit = min(limit, MAX_CHANGES_LIMIT)

    items = list(records)
    if path:
        items = [item for item in items if _same_path(str(item.get("path", "")), path)]
    total = len(items)
    start = offset
    page = items[start : start + limit]
    if not page:
        if not records:
            return "No changes recorded."
        if path and total == 0:
            return f"No changes recorded for path {path!r}."
        return f"No changes at offset {start} ({total} recorded)."

    page_blocks: list[str] = []
    for index, record in enumerate(page, start=start + 1):
        tool = record.get("tool", "")
        diff = str(record.get("diff", ""))
        if len(diff) > MAX_DIFF_CHARS:
            marker = "\n[truncated]"
            diff = diff[: MAX_DIFF_CHARS - len(marker)] + marker
        page_blocks.append(
            f"\n[{index}] {record.get('status', '')} {record.get('path', '')} "
            f"({tool})\n{diff}"
        )

    footer_reserve = 160
    shown: list[str] = []
    used = 0
    for block in page_blocks:
        if shown and used + len(block) + footer_reserve > MAX_CHANGES_OUTPUT_CHARS:
            break
        shown.append(block)
        used += len(block)

    end = start + len(shown)
    header = f"Changes {start + 1}-{end} of {total}"
    if path:
        header += f" (path={path})"
    blocks = [header, *shown]
    if end < total:
        blocks.append(
            f"\n... {total - end} more change(s); call read_changes with "
            f"offset={end} for the next page."
        )
    return "\n".join(blocks)
