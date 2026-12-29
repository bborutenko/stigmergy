"""The tool envelope a General node may be granted.

This is the General-node envelope: it includes the shell tool ``execute`` and
the file-removal tool ``delete``. The Planner, Builder and Judger are
restricted separately: Builder and Judger get only the six file tools (no
``execute``, no ``delete``), while the Planner adds ``execute`` for read-only
inspection but still has no ``delete``. So a General node's ``delete`` tool and
its shell are not reachable from Builder or Judger, and ``delete`` is not
reachable from the Planner.
"""

from __future__ import annotations

GENERAL_ENVELOPE: frozenset[str] = frozenset(
    {
        "ls",
        "read_file",
        "write_file",
        "edit_file",
        "delete",
        "glob",
        "grep",
        "execute",
        "search",
        "fetch_url",
        "run_query",
    }
)
