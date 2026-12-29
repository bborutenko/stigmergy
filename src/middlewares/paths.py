"""Local path resolution and validation helpers shared by the middlewares."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from deepagents.backends.filesystem import FilesystemBackend
from deepagents.backends.protocol import BackendProtocol
from deepagents.backends.utils import validate_path


class _LocalPathMixin:
    """Resolve virtual workspace paths to local paths for the bound backend."""

    backend: BackendProtocol | None = None

    def bind_backend(self, backend: BackendProtocol) -> None:
        """Receive the agent's backend from ``create_deep_agent``."""
        self.backend = backend

    def _local_path(self, validated_path: str) -> Path | None:
        """The local path for a validated virtual path, or ``None`` if not local.

        Non-local backends (for example a composite or remote backend) return
        ``None`` and the middleware passes the call through untouched.
        """
        if isinstance(self.backend, FilesystemBackend):
            try:
                return self.backend._resolve_path(validated_path)
            except (OSError, ValueError):
                return None
        if self.backend is not None:
            return None
        # Unbound middleware (unit use without an agent): fall back to the
        # configured workspace root so the helpers still work on real files.
        from workspace import workspace_root

        return (workspace_root() / validated_path.lstrip("/")).resolve()


def _validate(file_path: Any) -> str | None:
    if not isinstance(file_path, str):
        return None
    try:
        return validate_path(file_path)
    except ValueError:
        return None


def _same_path(left: Any, right: str) -> bool:
    if not isinstance(left, str):
        return False
    try:
        return validate_path(left) == right
    except ValueError:
        return left.lstrip("/") == right.lstrip("/")
