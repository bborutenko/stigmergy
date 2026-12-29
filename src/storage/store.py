"""The storage seam callers depend on.

A ``Store`` owns the durable state of runs, attempts, plans, checks, manifests,
reports, verdicts and arbitrary named artifacts. Callers talk to this protocol
and to the record dataclasses defined here; the SQLite implementation lives in
:mod:`storage.sqlite`.

Every record is keyed by ``run_id`` and ``attempt``. Saves are idempotent
upserts, so re-running one attempt replaces its rows rather than duplicating
them. The canonical artifacts (``plan.json``, ``graph.py``, ``checks.json``,
``manifest.json``, ``build_failure.json``, ``report.json`` and ``verdict.json``)
are mirrored automatically by their record save methods and cannot be written
through :meth:`Store.save_artifact`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, Sequence, runtime_checkable

from contracts import BuildFailure, CheckResult, GraphManifest, Plan, RunReport, Verdict


class StorageError(Exception):
    """A storage operation failed: constraint violation, closed store or I/O."""


class RecordNotFound(StorageError):
    """A record required by the caller does not exist."""


@dataclass(frozen=True, slots=True)
class StoredRun:
    """One row of the ``runs`` table."""

    run_id: str
    goal: str
    status: str
    reason: str
    created_at: str
    updated_at: str
    finished_at: str | None


@dataclass(frozen=True, slots=True)
class StoredAttempt:
    """One row of the ``attempts`` table."""

    run_id: str
    attempt: int
    status: str
    reason: str
    started_at: str
    finished_at: str | None


@dataclass(frozen=True, slots=True)
class ArtifactInfo:
    """Metadata of one stored artifact, without its content or any path."""

    name: str
    kind: str
    media_type: str
    size_bytes: int
    sha256: str
    created_at: str


@dataclass(frozen=True, slots=True)
class ArtifactRecord:
    """A stored artifact including its raw bytes."""

    name: str
    content: bytes
    kind: str
    media_type: str
    size_bytes: int
    sha256: str
    created_at: str


@runtime_checkable
class Store(Protocol):
    """The storage API the rest of stigmergy is written against."""

    @property
    def schema_version(self) -> int:
        """Version of the database schema this store opened."""
        ...

    def close(self) -> None:
        """Release the underlying connection."""
        ...

    # Lifecycle -----------------------------------------------------------

    def start_run(self, run_id: str, goal: str) -> None:
        """Record a new run in status ``running``."""
        ...

    def start_attempt(self, run_id: str, attempt: int) -> None:
        """Record a new attempt of an existing run in status ``running``."""
        ...

    def set_attempt_status(
        self, run_id: str, attempt: int, status: str, reason: str = ""
    ) -> None:
        """Update an attempt's status and reason, stamping ``finished_at`` on terminal states."""
        ...

    def record_attempt_error(self, run_id: str, attempt: int, detail: str) -> None:
        """Mark an attempt ``failed`` with ``detail`` as its reason."""
        ...

    def finish_attempt(self, run_id: str, attempt: int, reason: str = "") -> None:
        """Stamp an attempt's ``finished_at`` and reason, keeping its status."""
        ...

    def finish_run(self, run_id: str, status: str, reason: str = "") -> None:
        """Finalize a run with status ``completed`` or ``failed``."""
        ...

    def get_run(self, run_id: str) -> StoredRun | None:
        """Return the run row, or ``None`` if unknown."""
        ...

    def get_goal(self, run_id: str) -> str | None:
        """Return the goal of a run, or ``None`` if unknown."""
        ...

    def get_attempt(self, run_id: str, attempt: int) -> StoredAttempt | None:
        """Return one attempt row, or ``None`` if unknown."""
        ...

    def list_attempts(self, run_id: str) -> list[StoredAttempt]:
        """Return every attempt of a run ordered by attempt number."""
        ...

    # Records -------------------------------------------------------------

    def save_plan(self, run_id: str, attempt: int, plan: Plan) -> None:
        """Upsert the plan and its tasks, and mirror ``plan.json``."""
        ...

    def load_plan(self, run_id: str, attempt: int) -> Plan | None:
        """Return the plan stored for an attempt, or ``None``."""
        ...

    def save_source(self, run_id: str, attempt: int, source: str) -> None:
        """Upsert the authored ``graph.py`` source and mirror ``graph.py``."""
        ...

    def load_source(self, run_id: str, attempt: int) -> str | None:
        """Return the source stored for an attempt, or ``None``."""
        ...

    def save_checks(
        self, run_id: str, attempt: int, results: Sequence[CheckResult]
    ) -> None:
        """Replace the attempt's check results and mirror ``checks.json``."""
        ...

    def load_checks(self, run_id: str, attempt: int) -> list[CheckResult]:
        """Return the attempt's check results ordered by sequence."""
        ...

    def save_manifest(
        self, run_id: str, attempt: int, manifest: GraphManifest
    ) -> None:
        """Upsert the manifest and mirror ``manifest.json``."""
        ...

    def load_manifest(self, run_id: str, attempt: int) -> GraphManifest:
        """Return the manifest; raise :class:`RecordNotFound` when missing."""
        ...

    def save_failure(self, run_id: str, attempt: int, failure: BuildFailure) -> None:
        """Upsert the build failure and mirror ``build_failure.json``."""
        ...

    def load_failure(self, run_id: str, attempt: int) -> BuildFailure | None:
        """Return the build failure stored for an attempt, or ``None``."""
        ...

    def save_report(self, run_id: str, attempt: int, report: RunReport) -> None:
        """Upsert the run report and mirror ``report.json``."""
        ...

    def load_report(self, run_id: str, attempt: int) -> RunReport | None:
        """Return the report stored for an attempt, or ``None``."""
        ...

    def save_verdict(self, run_id: str, attempt: int, verdict: Verdict) -> None:
        """Upsert the verdict, update task statuses, and mirror ``verdict.json``."""
        ...

    def load_verdict(self, run_id: str, attempt: int) -> Verdict | None:
        """Return the verdict stored for an attempt, or ``None``."""
        ...

    def list_verdicts(self, run_id: str) -> list[Verdict]:
        """Return all verdicts of a run ordered by attempt number."""
        ...

    # Artifacts -----------------------------------------------------------

    def save_artifact(
        self,
        run_id: str,
        attempt: int,
        name: str,
        content: bytes | str,
        *,
        kind: str = "file",
        media_type: str = "application/octet-stream",
    ) -> ArtifactInfo:
        """Upsert an arbitrary artifact and return its stored metadata."""
        ...

    def list_artifacts(self, run_id: str, attempt: int) -> list[ArtifactInfo]:
        """Return metadata for every artifact of an attempt sorted by name."""
        ...

    def read_artifact(self, run_id: str, attempt: int, name: str) -> ArtifactRecord:
        """Return an artifact with its content; raise :class:`RecordNotFound` when missing."""
        ...
