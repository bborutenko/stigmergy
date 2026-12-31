"""Workspace root, path resolution and the deepagents backend.

Everything that touches the user's folder resolves its paths through this
module. Moving the root (``WORKSPACE_ROOT``) therefore moves the whole run, not
one tool.

Importing this module has no side effects: ``settings`` is imported lazily
inside :func:`workspace_root` and :func:`db_path`, because importing it
constructs ``Settings()`` and reads ``.env`` from the stigmergy repository root.
"""

from __future__ import annotations

from pathlib import Path

from deepagents.backends.local_shell import LocalShellBackend

from .docker_exec import DockerExecBackend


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


def workspace_backend() -> LocalShellBackend | DockerExecBackend:
    """A real-disk deepagents backend rooted at the workspace.

    Without it ``create_deep_agent`` falls back to ``StateBackend``, whose file
    tools read and write agent state instead of the user's files. With
    ``virtual_mode`` the root is the whole filesystem for the filesystem tools,
    so ``..`` and absolute paths cannot leave it.

    The shell backend is chosen from ``EXEC_BACKEND`` (read at call time):

    - ``"local"`` (default): :class:`LocalShellBackend`. File tools and the
      shell ``execute`` tool both run on the host with the working directory at
      the workspace root. ``virtual_mode`` confines only the file tools, not the
      host shell, and ``inherit_env=False`` scrubs the inherited environment so
      the shell does not see the process's secrets.
    - ``"docker"``: :class:`DockerExecBackend`. File tools still run on the host
      workspace, while ``execute`` runs inside the configured container at
      ``DOCKER_WORKDIR`` (bind-mounted from the workspace root). Startup checks
      run as the backend is constructed.
    """
    from config.settings import st

    if st.EXEC_BACKEND == "docker":
        return DockerExecBackend(
            root_dir=workspace_root(),
            container=st.DOCKER_CONTAINER,
            workdir=st.DOCKER_WORKDIR,
            timeout=st.DOCKER_TIMEOUT_S,
        )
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
