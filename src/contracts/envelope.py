"""The tool envelope a General node may be granted.

``execute`` and ``delete`` stay excluded: a General node must not run commands
against the host (the dynamic graph is generated at runtime) and must not
recursively delete files.
"""

from __future__ import annotations

GENERAL_ENVELOPE: frozenset[str] = frozenset(
    {
        "ls",
        "read_file",
        "write_file",
        "edit_file",
        "glob",
        "grep",
        "search",
        "fetch_url",
        "run_query",
    }
)
