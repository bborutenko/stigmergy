"""Restricted filesystem tool allowlists and middleware factory."""

from __future__ import annotations

from deepagents.backends.protocol import BackendProtocol
from deepagents.middleware.filesystem import FilesystemMiddleware

# The filesystem tools the Builder and Judger may see: the default six, with
# neither ``execute`` nor ``delete``. The Planner additionally gets ``execute``
# for read-only shell inspection (see :data:`PLANNER_FILESYSTEM_TOOLS`) but not
# ``delete``. The General agent keeps the default deepagents set, which
# includes both ``execute`` and ``delete``.
RESTRICTED_FILESYSTEM_TOOLS: tuple[str, ...] = (
    "ls",
    "read_file",
    "write_file",
    "edit_file",
    "glob",
    "grep",
)

# The Planner's allowlist: the restricted six plus ``execute`` (read-only shell
# inspection). It still excludes ``delete``.
PLANNER_FILESYSTEM_TOOLS: tuple[str, ...] = (*RESTRICTED_FILESYSTEM_TOOLS, "execute")


def restricted_filesystem_middleware(
    backend: BackendProtocol,
    *,
    tools: tuple[str, ...] = RESTRICTED_FILESYSTEM_TOOLS,
) -> FilesystemMiddleware:
    """A ``FilesystemMiddleware`` offering only the given ``tools`` allowlist.

    Defaults to :data:`RESTRICTED_FILESYSTEM_TOOLS` (the six-tool Builder and
    Judger set: no ``execute``, no ``delete``). The Planner passes
    :data:`PLANNER_FILESYSTEM_TOOLS` (six tools plus ``execute``, still no
    ``delete``). The General agent uses the default deepagents set, including
    ``execute`` and ``delete``.

    ``create_deep_agent`` replaces the default ``FilesystemMiddleware`` in its
    base stack by class name, and the ``tools=`` allowlist drops the remaining
    tools from the agent's tool list entirely, so any excluded tool is never
    reachable for the agent.
    """
    return FilesystemMiddleware(backend=backend, tools=list(tools))
