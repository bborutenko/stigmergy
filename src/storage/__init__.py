"""Persistence for runs, attempts and their artifacts.

``Store`` is the seam callers depend on; ``SQLiteStore`` is the SQLite-backed
implementation.
"""

from __future__ import annotations

from .description import DATABASE_GUIDE
from .sqlite import SCHEMA_VERSION, SQLiteStore
from .store import (
    ArtifactInfo,
    ArtifactRecord,
    RecordNotFound,
    StorageError,
    Store,
    StoredAttempt,
    StoredRun,
)

__all__ = [
    "ArtifactInfo",
    "ArtifactRecord",
    "DATABASE_GUIDE",
    "RecordNotFound",
    "SCHEMA_VERSION",
    "SQLiteStore",
    "StorageError",
    "Store",
    "StoredAttempt",
    "StoredRun",
]
