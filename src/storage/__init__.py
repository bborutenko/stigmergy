"""Where a build's artifacts land.

The store is file-based today: one directory per attempt under the artifact
root. SQLite replaces this layer later, so callers depend on ``ArtifactStore``
and the deterministic file names it writes, not on the directory layout.
"""

from __future__ import annotations

from .artifacts import DEFAULT_ARTIFACT_ROOT, ArtifactStore

__all__ = ["DEFAULT_ARTIFACT_ROOT", "ArtifactStore"]
