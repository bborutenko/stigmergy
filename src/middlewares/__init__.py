"""Agent middleware shared by the planner and the workspace workers.

Two middleware cooperate over the agent's ``changes`` state:

- :class:`ReadCacheMiddleware` remembers the fingerprint (size, mtime) of every
  successful text ``read_file`` and answers an unchanged repeat read with a
  short stub instead of resending the file. When the file changed it still
  reads it, but prepends a notice so the model knows the earlier content is
  stale.
- :class:`ChangeMiddleware` wraps the mutating file tools (``write_file``,
  ``edit_file``, ``delete``), captures the file before and after the call, and
  appends a unified diff record to ``changes``.

The change state is a plain list of JSON-serialisable dicts, so it can travel
through checkpoints and static-graph state without a custom serializer.
"""

from __future__ import annotations

from .changes import MUTATING_TOOLS, ChangeMiddleware
from .filesystem import (
    PLANNER_FILESYSTEM_TOOLS,
    RESTRICTED_FILESYSTEM_TOOLS,
    restricted_filesystem_middleware,
)
from .read_cache import (
    DEFAULT_READ_LIMIT,
    DEFAULT_READ_OFFSET,
    MAX_CACHED_FILE_BYTES,
    READ_ANNOTATION_KEY,
    ReadCacheMiddleware,
)
from .stack import workspace_middlewares
from .state import ChangesState

__all__ = [
    "ChangeMiddleware",
    "ChangesState",
    "DEFAULT_READ_LIMIT",
    "DEFAULT_READ_OFFSET",
    "MAX_CACHED_FILE_BYTES",
    "MUTATING_TOOLS",
    "PLANNER_FILESYSTEM_TOOLS",
    "READ_ANNOTATION_KEY",
    "RESTRICTED_FILESYSTEM_TOOLS",
    "ReadCacheMiddleware",
    "restricted_filesystem_middleware",
    "workspace_middlewares",
]
