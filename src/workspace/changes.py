"""Change records: file fingerprints and unified diff capture.

A file change record is plain JSON-serialisable state, not a live object, so
the graph checkpointers can store it without special handling.
"""

from __future__ import annotations

import difflib
import os
from pathlib import Path
from typing import Any

# A file change record is plain JSON-serialisable state, not a live object, so
# the graph checkpointers can store it without special handling.
ChangeRecord = dict[str, Any]

# Inputs larger than this are truncated before building a diff; the resulting
# diff is capped separately so one huge edit cannot flood the model's context.
MAX_DIFF_INPUT_CHARS = 200_000
MAX_DIFF_CHARS = 8_000


def stat_fingerprint(path: str | Path) -> tuple[int, int] | None:
    """The file's ``(size, mtime_ns)`` fingerprint, or ``None`` if it is absent.

    The read cache compares fingerprints to decide whether a previous
    ``read_file`` result is still current. Any ``OSError`` (missing path,
    unreadable stat) is treated as "no stable fingerprint" rather than an
    error, because the cache is an optimisation and must not block the read.
    """
    try:
        result = os.stat(path)
    except OSError:
        return None
    return (result.st_size, result.st_mtime_ns)


def file_stat(path: str | Path) -> tuple[int, int] | None:
    """Alias for :func:`stat_fingerprint`, for callers that prefer the noun."""
    return stat_fingerprint(path)


def _is_binary(value: str | bytes | bytearray) -> bool:
    if isinstance(value, (bytes, bytearray)):
        return b"\x00" in value or _decode_text(value) is None
    return "\x00" in value


def _decode_text(value: str | bytes | bytearray) -> str | None:
    if isinstance(value, str):
        return value
    try:
        return bytes(value).decode("utf-8")
    except UnicodeDecodeError:
        return None


def _size(value: str | bytes | bytearray | None) -> int:
    if value is None:
        return 0
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    return len(value)


def _unified_diff(
    path: str, before: str | None, after: str | None
) -> str:
    label = path.lstrip("/")
    fromfile = "/dev/null" if before is None else f"a/{label}"
    tofile = "/dev/null" if after is None else f"b/{label}"
    before_lines = [] if before is None else before.splitlines()
    after_lines = [] if after is None else after.splitlines()
    return "\n".join(
        difflib.unified_diff(
            before_lines,
            after_lines,
            fromfile=fromfile,
            tofile=tofile,
            lineterm="",
        )
    )


def build_change_record(
    path: str,
    before: str | bytes | None,
    after: str | bytes | None,
    *,
    tool: str,
) -> ChangeRecord | None:
    """Build one JSON-serialisable change record for a successful mutation.

    ``before`` and ``after`` are the file contents around the tool call;
    ``None`` means the file did not exist on that side (create or delete).
    Returns ``None`` when there is nothing to record: both sides missing, or
    the content did not actually change.

    Text changes become a unified diff with ``a/<path>`` / ``b/<path>`` (and
    ``/dev/null`` for the missing side). Binary changes keep only a summary.
    Inputs above :data:`MAX_DIFF_INPUT_CHARS` and diffs above
    :data:`MAX_DIFF_CHARS` are capped and marked ``truncated``; the marker
    tells the reader to read the file for the full content.
    """
    if before is None and after is None:
        return None
    if before == after:
        return None
    if before in (None, "", b"") and after in (None, "", b""):
        return None

    if (before is not None and _is_binary(before)) or (
        after is not None and _is_binary(after)
    ):
        action = (
            "created"
            if before is None
            else "deleted"
            if after is None
            else "modified"
        )
        diff = (
            f"Binary file {path} {action}: "
            f"{_size(before)} -> {_size(after)} bytes"
        )
        return {"path": path, "tool": tool, "status": "binary", "diff": diff}

    before_text = _decode_text(before) if before is not None else None
    after_text = _decode_text(after) if after is not None else None

    truncated_input = False
    if before_text is not None and len(before_text) > MAX_DIFF_INPUT_CHARS:
        before_text = before_text[:MAX_DIFF_INPUT_CHARS]
        truncated_input = True
    if after_text is not None and len(after_text) > MAX_DIFF_INPUT_CHARS:
        after_text = after_text[:MAX_DIFF_INPUT_CHARS]
        truncated_input = True

    if before is None:
        status = "created"
    elif after is None:
        status = "deleted"
    else:
        status = "modified"

    diff = _unified_diff(path, before_text, after_text)
    if not diff:
        diff = f"{status}: {path}"
    if len(diff) > MAX_DIFF_CHARS or truncated_input:
        status = "truncated"
        marker = (
            "\n[truncated: the change is too large to show in full; "
            "read the file to see the complete content]"
        )
        budget = max(0, MAX_DIFF_CHARS - len(marker))
        diff = diff[:budget] + marker
    return {"path": path, "tool": tool, "status": status, "diff": diff}
