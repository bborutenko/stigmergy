"""The one home of the run's working root and change-record primitives.

Everything that touches the user's folder — the agents' built-in file tools, the
custom ``search``/``run_query`` tools, and the SQLite database — resolves its
paths through this package. Moving the root (``WORKSPACE_ROOT``) therefore moves
the whole run, not one tool.

Importing this package has no side effects: ``settings`` is imported lazily
inside :func:`workspace_root` and :func:`db_path`, because importing it
constructs ``Settings()`` and reads ``.env`` from the stigmergy repository root.
"""

from __future__ import annotations

from .changes import (
    MAX_DIFF_CHARS,
    MAX_DIFF_INPUT_CHARS,
    ChangeRecord,
    build_change_record,
    file_stat,
    stat_fingerprint,
)
from .docker_exec import DockerEnvironmentError, DockerExecBackend
from .extraction import extract_changes
from .formatting import (
    DEFAULT_CHANGES_LIMIT,
    MAX_CHANGES_LIMIT,
    MAX_CHANGES_OUTPUT_CHARS,
    format_changes,
)
from .paths import (
    db_path,
    resolve_in_workspace,
    workspace_backend,
    workspace_root,
)

__all__ = [
    "ChangeRecord",
    "DEFAULT_CHANGES_LIMIT",
    "DockerEnvironmentError",
    "DockerExecBackend",
    "MAX_CHANGES_LIMIT",
    "MAX_CHANGES_OUTPUT_CHARS",
    "MAX_DIFF_CHARS",
    "MAX_DIFF_INPUT_CHARS",
    "build_change_record",
    "db_path",
    "extract_changes",
    "file_stat",
    "format_changes",
    "resolve_in_workspace",
    "stat_fingerprint",
    "workspace_backend",
    "workspace_root",
]
