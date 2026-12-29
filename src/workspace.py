"""The one home of the run's working root.

Everything that touches the user's folder — the agents' built-in file tools, the
custom ``search``/``run_query`` tools, and the SQLite database — resolves its
paths through this module. Moving the root (``WORKSPACE_ROOT``) therefore moves
the whole run, not one tool.

Importing this module has no side effects: ``settings`` is imported lazily
inside :func:`workspace_root` and :func:`db_path`, because importing it
constructs ``Settings()`` and reads ``.env`` from the stigmergy repository root.
"""

from __future__ import annotations

from pathlib import Path

from deepagents.backends.local_shell import LocalShellBackend


def workspace_root() -> Path:
    """The configured working root, as an absolute path.

    Read from ``WORKSPACE_ROOT`` at call time, not at import time, so the CLI can
    set the environment variable before anything builds an agent or a store.
    """
    from config.settings import st

    return Path(st.WORKSPACE_ROOT).expanduser().resolve()


def resolve_in_workspace(path: str) -> Path:
    """Resolve ``path`` to an absolute path.

    A relative ``path`` is resolved under :func:`workspace_root`, so ``"."`` is
    the workspace and not the process cwd. An absolute ``path`` is returned
    resolved as it is: the caller named a place outside the workspace on purpose,
    and the agent's backend is what refuses such an escape for the model.
    """
    candidate = Path(path)
    if candidate.is_absolute():
        return candidate.resolve()
    return (workspace_root() / candidate).resolve()


def workspace_backend() -> LocalShellBackend:
    """A real-disk deepagents backend rooted at the workspace.

    Without it ``create_deep_agent`` falls back to ``StateBackend``, whose file
    tools read and write agent state instead of the user's files. With
    ``virtual_mode`` the root is the whole filesystem for the model, so ``..``
    and absolute paths cannot leave it; shell execution stays out of reach
    because every harness profile excludes the ``execute`` tool.
    """
    return LocalShellBackend(
        root_dir=workspace_root(), virtual_mode=True, inherit_env=False
    )


def db_path() -> Path:
    """The SQLite database file.

    Read from ``DB_PATH`` at call time. A relative path is resolved under
    :func:`workspace_root`, so the database sits hidden inside the workspace;
    an absolute path is returned expanded as it is.
    """
    from config.settings import st

    path = Path(st.DB_PATH).expanduser()
    if path.is_absolute():
        return path
    return workspace_root() / path
