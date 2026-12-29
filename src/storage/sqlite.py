"""A SQLite implementation of :class:`storage.store.Store`.

One connection is owned by the store and guarded by a re-entrant lock, so a
single instance can be shared between threads. File-backed databases run in WAL
mode so readers do not block on a writer; ``:memory:`` databases skip WAL
because SQLite ignores it there.

The schema is created idempotently with ``CREATE TABLE IF NOT EXISTS`` and its
version is tracked with ``PRAGMA user_version``. Opening a database written by
a newer schema raises :class:`StorageError` instead of guessing at its shape.

Timestamps are UTC ISO-8601 strings. All multi-row saves run in one transaction
and are idempotent upserts: saving the same attempt again replaces its rows.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from contracts import BuildFailure, CheckResult, GraphManifest, Plan, RunReport, Verdict

from .store import (
    ArtifactInfo,
    ArtifactRecord,
    RecordNotFound,
    StorageError,
    StoredAttempt,
    StoredRun,
)

SCHEMA_VERSION = 1

_RUN_STATUSES = ("running", "completed", "failed")
_FINAL_RUN_STATUSES = ("completed", "failed")
_ATTEMPT_STATUSES = (
    "running",
    "planned",
    "built",
    "build_failed",
    "executed",
    "passed",
    "rejected",
    "failed",
)
_TERMINAL_ATTEMPT_STATUSES = ("build_failed", "passed", "rejected", "failed")

_RESERVED_ARTIFACTS = frozenset(
    {
        "plan.json",
        "graph.py",
        "checks.json",
        "manifest.json",
        "build_failure.json",
        "report.json",
        "verdict.json",
    }
)

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS runs (
      run_id TEXT PRIMARY KEY,
      goal TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'running'
          CHECK (status IN ('running', 'completed', 'failed')),
      reason TEXT NOT NULL DEFAULT '',
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL,
      finished_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS attempts (
      run_id TEXT NOT NULL,
      attempt INTEGER NOT NULL CHECK (attempt >= 1),
      status TEXT NOT NULL DEFAULT 'running'
          CHECK (status IN ('running','planned','built','build_failed','executed','passed','rejected','failed')),
      reason TEXT NOT NULL DEFAULT '',
      started_at TEXT NOT NULL,
      finished_at TEXT,
      PRIMARY KEY (run_id, attempt),
      FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS plans (
      plan_id INTEGER PRIMARY KEY AUTOINCREMENT,
      run_id TEXT NOT NULL,
      attempt INTEGER NOT NULL,
      description TEXT NOT NULL,
      sequence_json TEXT NOT NULL,
      created_at TEXT NOT NULL,
      UNIQUE (run_id, attempt),
      FOREIGN KEY (run_id, attempt) REFERENCES attempts(run_id, attempt) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tasks (
      task_id INTEGER PRIMARY KEY AUTOINCREMENT,
      plan_id INTEGER NOT NULL,
      task_key TEXT NOT NULL,
      position INTEGER NOT NULL,
      description TEXT NOT NULL,
      relevant_files_json TEXT NOT NULL,
      tools_json TEXT NOT NULL,
      status TEXT CHECK (status IN ('done', 'incomplete', 'failed')),
      UNIQUE (plan_id, task_key),
      FOREIGN KEY (plan_id) REFERENCES plans(plan_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS graph_sources (
      run_id TEXT NOT NULL,
      attempt INTEGER NOT NULL,
      source TEXT NOT NULL,
      sha256 TEXT NOT NULL,
      updated_at TEXT NOT NULL,
      PRIMARY KEY (run_id, attempt),
      FOREIGN KEY (run_id, attempt) REFERENCES attempts(run_id, attempt) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS check_results (
      check_id INTEGER PRIMARY KEY AUTOINCREMENT,
      run_id TEXT NOT NULL,
      attempt INTEGER NOT NULL,
      seq INTEGER NOT NULL,
      rung TEXT NOT NULL,
      ok INTEGER NOT NULL CHECK (ok IN (0, 1)),
      payload_json TEXT NOT NULL,
      created_at TEXT NOT NULL,
      UNIQUE (run_id, attempt, seq),
      FOREIGN KEY (run_id, attempt) REFERENCES attempts(run_id, attempt) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS graph_manifests (
      manifest_id INTEGER PRIMARY KEY AUTOINCREMENT,
      run_id TEXT NOT NULL,
      attempt INTEGER NOT NULL,
      manifest_json TEXT NOT NULL,
      manifest_sha256 TEXT NOT NULL,
      created_at TEXT NOT NULL,
      UNIQUE (run_id, attempt),
      FOREIGN KEY (run_id, attempt) REFERENCES attempts(run_id, attempt) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS build_failures (
      failure_id INTEGER PRIMARY KEY AUTOINCREMENT,
      run_id TEXT NOT NULL,
      attempt INTEGER NOT NULL,
      reason TEXT NOT NULL,
      failure_json TEXT NOT NULL,
      created_at TEXT NOT NULL,
      UNIQUE (run_id, attempt),
      FOREIGN KEY (run_id, attempt) REFERENCES attempts(run_id, attempt) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS run_reports (
      report_id INTEGER PRIMARY KEY AUTOINCREMENT,
      run_id TEXT NOT NULL,
      attempt INTEGER NOT NULL,
      outcome TEXT NOT NULL,
      summary TEXT NOT NULL,
      report_json TEXT NOT NULL,
      created_at TEXT NOT NULL,
      UNIQUE (run_id, attempt),
      FOREIGN KEY (run_id, attempt) REFERENCES attempts(run_id, attempt) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS verdicts (
      verdict_id INTEGER PRIMARY KEY AUTOINCREMENT,
      run_id TEXT NOT NULL,
      attempt INTEGER NOT NULL,
      passed INTEGER NOT NULL CHECK (passed IN (0, 1)),
      summary TEXT NOT NULL,
      verdict_json TEXT NOT NULL,
      created_at TEXT NOT NULL,
      UNIQUE (run_id, attempt),
      FOREIGN KEY (run_id, attempt) REFERENCES attempts(run_id, attempt) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS artifacts (
      artifact_id INTEGER PRIMARY KEY AUTOINCREMENT,
      run_id TEXT NOT NULL,
      attempt INTEGER NOT NULL,
      name TEXT NOT NULL,
      kind TEXT NOT NULL DEFAULT 'file',
      media_type TEXT NOT NULL DEFAULT 'application/octet-stream',
      content BLOB NOT NULL,
      sha256 TEXT NOT NULL,
      size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
      created_at TEXT NOT NULL,
      UNIQUE (run_id, attempt, name),
      FOREIGN KEY (run_id, attempt) REFERENCES attempts(run_id, attempt) ON DELETE CASCADE
    )
    """,
)


class SQLiteStore:
    """SQLite-backed implementation of :class:`storage.store.Store`."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        """Open ``path`` (or an in-memory database) and ensure the schema exists."""
        db_path = str(path)
        if db_path != ":memory:":
            parent = Path(db_path).parent
            if parent and not parent.exists():
                parent.mkdir(parents=True, exist_ok=True)

        self._path = db_path
        self._lock = threading.RLock()
        self._closed = False
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        try:
            self._initialize()
        except Exception:
            self._conn.close()
            self._closed = True
            raise

    def _initialize(self) -> None:
        conn = self._conn
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        if self._path != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")

        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version > SCHEMA_VERSION:
            raise StorageError(
                f"database schema version {version} is newer than supported version "
                f"{SCHEMA_VERSION} for {self._path!r}"
            )

        with conn:
            for statement in _SCHEMA:
                conn.execute(statement)
            if version == 0:
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @property
    def schema_version(self) -> int:
        """Version of the database schema, read from ``PRAGMA user_version``."""
        with self._lock:
            self._ensure_open()
            row = self._conn.execute("PRAGMA user_version").fetchone()
            return int(row[0])

    def close(self) -> None:
        """Close the connection; calling it twice is harmless."""
        with self._lock:
            if self._closed:
                return
            self._conn.close()
            self._closed = True

    def __enter__(self) -> "SQLiteStore":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def _ensure_open(self) -> None:
        if self._closed:
            raise StorageError("the store is closed")

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        with self._lock:
            self._ensure_open()
            try:
                with self._conn:
                    yield
            except sqlite3.IntegrityError as exc:
                raise StorageError(str(exc)) from exc

    # Lifecycle -----------------------------------------------------------

    def start_run(self, run_id: str, goal: str) -> None:
        """Insert a run in status ``running``; an existing row keeps its state."""
        _validate_run_id(run_id)
        now = _now()
        with self._transaction():
            self._conn.execute(
                """
                INSERT INTO runs (run_id, goal, status, reason, created_at, updated_at)
                VALUES (?, ?, 'running', '', ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET goal = excluded.goal
                """,
                (run_id, goal, now, now),
            )

    def start_attempt(self, run_id: str, attempt: int) -> None:
        """Insert or reset an attempt in status ``running``."""
        _validate_run_id(run_id)
        now = _now()
        with self._transaction():
            self._conn.execute(
                """
                INSERT INTO attempts (run_id, attempt, status, reason, started_at, finished_at)
                VALUES (?, ?, 'running', '', ?, NULL)
                ON CONFLICT(run_id, attempt) DO UPDATE SET
                    status = 'running',
                    reason = '',
                    started_at = excluded.started_at,
                    finished_at = NULL
                """,
                (run_id, attempt, now),
            )

    def set_attempt_status(
        self, run_id: str, attempt: int, status: str, reason: str = ""
    ) -> None:
        """Update an attempt's status and reason; terminal statuses stamp ``finished_at``."""
        _validate_run_id(run_id)
        if status not in _ATTEMPT_STATUSES:
            raise ValueError(
                f"unknown attempt status {status!r}; expected one of {list(_ATTEMPT_STATUSES)}"
            )
        finished_at = _now() if status in _TERMINAL_ATTEMPT_STATUSES else None
        with self._transaction():
            cursor = self._conn.execute(
                """
                UPDATE attempts
                SET status = ?, reason = ?, finished_at = ?
                WHERE run_id = ? AND attempt = ?
                """,
                (status, reason, finished_at, run_id, attempt),
            )
            if cursor.rowcount == 0:
                raise RecordNotFound(f"attempt {attempt} of run {run_id!r} does not exist")

    def record_attempt_error(self, run_id: str, attempt: int, detail: str) -> None:
        """Mark an attempt ``failed`` with ``detail`` and stamp ``finished_at``."""
        self.set_attempt_status(run_id, attempt, "failed", detail)

    def finish_attempt(self, run_id: str, attempt: int, reason: str = "") -> None:
        """Stamp ``finished_at`` and ``reason`` while keeping the current status."""
        _validate_run_id(run_id)
        now = _now()
        with self._transaction():
            cursor = self._conn.execute(
                """
                UPDATE attempts
                SET reason = ?, finished_at = ?
                WHERE run_id = ? AND attempt = ?
                """,
                (reason, now, run_id, attempt),
            )
            if cursor.rowcount == 0:
                raise RecordNotFound(f"attempt {attempt} of run {run_id!r} does not exist")

    def finish_run(self, run_id: str, status: str, reason: str = "") -> None:
        """Finalize a run with status ``completed`` or ``failed``."""
        _validate_run_id(run_id)
        if status not in _FINAL_RUN_STATUSES:
            raise ValueError(
                f"run can only be finished as {list(_FINAL_RUN_STATUSES)}, not {status!r}"
            )
        now = _now()
        with self._transaction():
            cursor = self._conn.execute(
                """
                UPDATE runs
                SET status = ?, reason = ?, updated_at = ?, finished_at = ?
                WHERE run_id = ?
                """,
                (status, reason, now, now, run_id),
            )
            if cursor.rowcount == 0:
                raise RecordNotFound(f"run {run_id!r} does not exist")

    def get_run(self, run_id: str) -> StoredRun | None:
        """Return the run row, or ``None`` if unknown."""
        _validate_run_id(run_id)
        with self._lock:
            self._ensure_open()
            row = self._conn.execute(
                """
                SELECT run_id, goal, status, reason, created_at, updated_at, finished_at
                FROM runs WHERE run_id = ?
                """,
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        return StoredRun(
            run_id=row["run_id"],
            goal=row["goal"],
            status=row["status"],
            reason=row["reason"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            finished_at=row["finished_at"],
        )

    def get_goal(self, run_id: str) -> str | None:
        """Return the goal of a run, or ``None`` if unknown."""
        _validate_run_id(run_id)
        with self._lock:
            self._ensure_open()
            row = self._conn.execute(
                "SELECT goal FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        return None if row is None else str(row["goal"])

    def get_attempt(self, run_id: str, attempt: int) -> StoredAttempt | None:
        """Return one attempt row, or ``None`` if unknown."""
        _validate_run_id(run_id)
        with self._lock:
            self._ensure_open()
            row = self._conn.execute(
                """
                SELECT run_id, attempt, status, reason, started_at, finished_at
                FROM attempts WHERE run_id = ? AND attempt = ?
                """,
                (run_id, attempt),
            ).fetchone()
        if row is None:
            return None
        return _attempt_from_row(row)

    def list_attempts(self, run_id: str) -> list[StoredAttempt]:
        """Return every attempt of a run ordered by attempt number."""
        _validate_run_id(run_id)
        with self._lock:
            self._ensure_open()
            rows = self._conn.execute(
                """
                SELECT run_id, attempt, status, reason, started_at, finished_at
                FROM attempts WHERE run_id = ? ORDER BY attempt
                """,
                (run_id,),
            ).fetchall()
        return [_attempt_from_row(row) for row in rows]

    # Records -------------------------------------------------------------

    def save_plan(self, run_id: str, attempt: int, plan: Plan) -> None:
        """Upsert the plan and its tasks, and mirror ``plan.json``."""
        _validate_run_id(run_id)
        now = _now()
        with self._transaction():
            self._conn.execute(
                """
                INSERT INTO plans (run_id, attempt, description, sequence_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(run_id, attempt) DO UPDATE SET
                    description = excluded.description,
                    sequence_json = excluded.sequence_json,
                    created_at = excluded.created_at
                """,
                (
                    run_id,
                    attempt,
                    plan.description,
                    json.dumps(plan.sequence, ensure_ascii=False),
                    now,
                ),
            )
            row = self._conn.execute(
                "SELECT plan_id FROM plans WHERE run_id = ? AND attempt = ?",
                (run_id, attempt),
            ).fetchone()
            plan_id = int(row["plan_id"])
            self._conn.execute("DELETE FROM tasks WHERE plan_id = ?", (plan_id,))

            task_by_id = {task.id: task for task in plan.tasks}
            order = list(plan.sequence) if plan.sequence else [t.id for t in plan.tasks]
            ordered = [task_by_id[key] for key in order if key in task_by_id]
            seen = set(order)
            ordered.extend(task for task in plan.tasks if task.id not in seen)
            for position, task in enumerate(ordered):
                self._conn.execute(
                    """
                    INSERT INTO tasks (
                        plan_id, task_key, position, description,
                        relevant_files_json, tools_json, status
                    ) VALUES (?, ?, ?, ?, ?, ?, NULL)
                    """,
                    (
                        plan_id,
                        task.id,
                        position,
                        task.description,
                        json.dumps(task.relevant_files, ensure_ascii=False),
                        json.dumps(task.tools, ensure_ascii=False),
                    ),
                )

            self._upsert_artifact(
                run_id,
                attempt,
                "plan.json",
                (plan.model_dump_json(indent=2) + "\n").encode("utf-8"),
                kind="plan",
                media_type="application/json",
                now=now,
            )

    def load_plan(self, run_id: str, attempt: int) -> Plan | None:
        """Rebuild the plan stored for an attempt, or ``None`` if there is none."""
        _validate_run_id(run_id)
        with self._lock:
            self._ensure_open()
            row = self._conn.execute(
                """
                SELECT plan_id, description, sequence_json
                FROM plans WHERE run_id = ? AND attempt = ?
                """,
                (run_id, attempt),
            ).fetchone()
            if row is None:
                return None
            task_rows = self._conn.execute(
                """
                SELECT task_key, description, relevant_files_json, tools_json
                FROM tasks WHERE plan_id = ? ORDER BY position
                """,
                (row["plan_id"],),
            ).fetchall()
        tasks = [
            {
                "id": task_row["task_key"],
                "description": task_row["description"],
                "relevant_files": json.loads(task_row["relevant_files_json"]),
                "tools": json.loads(task_row["tools_json"]),
            }
            for task_row in task_rows
        ]
        return Plan(
            description=row["description"],
            tasks=tasks,
            sequence=json.loads(row["sequence_json"]),
        )

    def save_source(self, run_id: str, attempt: int, source: str) -> None:
        """Upsert the authored source, its hash, and mirror ``graph.py``."""
        _validate_run_id(run_id)
        now = _now()
        data = source.encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        with self._transaction():
            self._conn.execute(
                """
                INSERT INTO graph_sources (run_id, attempt, source, sha256, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(run_id, attempt) DO UPDATE SET
                    source = excluded.source,
                    sha256 = excluded.sha256,
                    updated_at = excluded.updated_at
                """,
                (run_id, attempt, source, digest, now),
            )
            self._upsert_artifact(
                run_id,
                attempt,
                "graph.py",
                data,
                kind="source",
                media_type="text/x-python",
                now=now,
            )

    def load_source(self, run_id: str, attempt: int) -> str | None:
        """Return the source stored for an attempt, or ``None``."""
        _validate_run_id(run_id)
        with self._lock:
            self._ensure_open()
            row = self._conn.execute(
                "SELECT source FROM graph_sources WHERE run_id = ? AND attempt = ?",
                (run_id, attempt),
            ).fetchone()
        return None if row is None else str(row["source"])

    def save_checks(
        self, run_id: str, attempt: int, results: Sequence[CheckResult]
    ) -> None:
        """Replace the attempt's check results and mirror ``checks.json``."""
        _validate_run_id(run_id)
        now = _now()
        ordered = list(results)
        with self._transaction():
            self._conn.execute(
                "DELETE FROM check_results WHERE run_id = ? AND attempt = ?",
                (run_id, attempt),
            )
            for seq, result in enumerate(ordered):
                self._conn.execute(
                    """
                    INSERT INTO check_results (
                        run_id, attempt, seq, rung, ok, payload_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        attempt,
                        seq,
                        str(result.rung.value),
                        1 if result.ok else 0,
                        result.model_dump_json(),
                        now,
                    ),
                )
            payload = [result.model_dump(mode="json") for result in ordered]
            self._upsert_artifact(
                run_id,
                attempt,
                "checks.json",
                (_json(payload)).encode("utf-8"),
                kind="checks",
                media_type="application/json",
                now=now,
            )

    def load_checks(self, run_id: str, attempt: int) -> list[CheckResult]:
        """Return the attempt's check results ordered by sequence."""
        _validate_run_id(run_id)
        with self._lock:
            self._ensure_open()
            rows = self._conn.execute(
                """
                SELECT payload_json FROM check_results
                WHERE run_id = ? AND attempt = ?
                ORDER BY seq
                """,
                (run_id, attempt),
            ).fetchall()
        return [CheckResult.model_validate_json(row["payload_json"]) for row in rows]

    def save_manifest(
        self, run_id: str, attempt: int, manifest: GraphManifest
    ) -> None:
        """Upsert the manifest with its SHA-256 and mirror ``manifest.json``."""
        _validate_run_id(run_id)
        now = _now()
        text = manifest.model_dump_json(indent=2) + "\n"
        data = text.encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        with self._transaction():
            self._conn.execute(
                """
                INSERT INTO graph_manifests (
                    run_id, attempt, manifest_json, manifest_sha256, created_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(run_id, attempt) DO UPDATE SET
                    manifest_json = excluded.manifest_json,
                    manifest_sha256 = excluded.manifest_sha256,
                    created_at = excluded.created_at
                """,
                (run_id, attempt, text, digest, now),
            )
            self._upsert_artifact(
                run_id,
                attempt,
                "manifest.json",
                data,
                kind="manifest",
                media_type="application/json",
                now=now,
            )

    def load_manifest(self, run_id: str, attempt: int) -> GraphManifest:
        """Return the manifest; raise :class:`RecordNotFound` when missing."""
        _validate_run_id(run_id)
        with self._lock:
            self._ensure_open()
            row = self._conn.execute(
                "SELECT manifest_json FROM graph_manifests WHERE run_id = ? AND attempt = ?",
                (run_id, attempt),
            ).fetchone()
        if row is None:
            raise RecordNotFound(
                f"no manifest recorded for run {run_id!r} attempt {attempt}"
            )
        return GraphManifest.model_validate_json(row["manifest_json"])

    def save_failure(self, run_id: str, attempt: int, failure: BuildFailure) -> None:
        """Upsert the build failure and mirror ``build_failure.json``."""
        _validate_run_id(run_id)
        now = _now()
        text = failure.model_dump_json(indent=2) + "\n"
        with self._transaction():
            self._conn.execute(
                """
                INSERT INTO build_failures (
                    run_id, attempt, reason, failure_json, created_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(run_id, attempt) DO UPDATE SET
                    reason = excluded.reason,
                    failure_json = excluded.failure_json,
                    created_at = excluded.created_at
                """,
                (run_id, attempt, str(failure.reason), text, now),
            )
            self._upsert_artifact(
                run_id,
                attempt,
                "build_failure.json",
                text.encode("utf-8"),
                kind="build_failure",
                media_type="application/json",
                now=now,
            )

    def load_failure(self, run_id: str, attempt: int) -> BuildFailure | None:
        """Return the build failure stored for an attempt, or ``None``."""
        _validate_run_id(run_id)
        with self._lock:
            self._ensure_open()
            row = self._conn.execute(
                "SELECT failure_json FROM build_failures WHERE run_id = ? AND attempt = ?",
                (run_id, attempt),
            ).fetchone()
        if row is None:
            return None
        return BuildFailure.model_validate_json(row["failure_json"])

    def save_report(self, run_id: str, attempt: int, report: RunReport) -> None:
        """Upsert the run report and mirror ``report.json``."""
        _validate_run_id(run_id)
        now = _now()
        text = report.model_dump_json(indent=2) + "\n"
        with self._transaction():
            self._conn.execute(
                """
                INSERT INTO run_reports (
                    run_id, attempt, outcome, summary, report_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, attempt) DO UPDATE SET
                    outcome = excluded.outcome,
                    summary = excluded.summary,
                    report_json = excluded.report_json,
                    created_at = excluded.created_at
                """,
                (run_id, attempt, report.outcome, report.summary, text, now),
            )
            self._upsert_artifact(
                run_id,
                attempt,
                "report.json",
                text.encode("utf-8"),
                kind="report",
                media_type="application/json",
                now=now,
            )

    def load_report(self, run_id: str, attempt: int) -> RunReport | None:
        """Return the report stored for an attempt, or ``None``."""
        _validate_run_id(run_id)
        with self._lock:
            self._ensure_open()
            row = self._conn.execute(
                "SELECT report_json FROM run_reports WHERE run_id = ? AND attempt = ?",
                (run_id, attempt),
            ).fetchone()
        if row is None:
            return None
        return RunReport.model_validate_json(row["report_json"])

    def save_verdict(self, run_id: str, attempt: int, verdict: Verdict) -> None:
        """Upsert the verdict, update task statuses, and mirror ``verdict.json``."""
        _validate_run_id(run_id)
        now = _now()
        text = verdict.model_dump_json(indent=2) + "\n"
        with self._transaction():
            self._conn.execute(
                """
                INSERT INTO verdicts (
                    run_id, attempt, passed, summary, verdict_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, attempt) DO UPDATE SET
                    passed = excluded.passed,
                    summary = excluded.summary,
                    verdict_json = excluded.verdict_json,
                    created_at = excluded.created_at
                """,
                (
                    run_id,
                    attempt,
                    1 if verdict.passed else 0,
                    verdict.summary,
                    text,
                    now,
                ),
            )
            plan_row = self._conn.execute(
                "SELECT plan_id FROM plans WHERE run_id = ? AND attempt = ?",
                (run_id, attempt),
            ).fetchone()
            if plan_row is not None:
                plan_id = int(plan_row["plan_id"])
                for task_verdict in verdict.per_task:
                    self._conn.execute(
                        """
                        UPDATE tasks SET status = ?
                        WHERE plan_id = ? AND task_key = ?
                        """,
                        (task_verdict.status, plan_id, task_verdict.task_id),
                    )
            self._upsert_artifact(
                run_id,
                attempt,
                "verdict.json",
                text.encode("utf-8"),
                kind="verdict",
                media_type="application/json",
                now=now,
            )

    def load_verdict(self, run_id: str, attempt: int) -> Verdict | None:
        """Return the verdict stored for an attempt, or ``None``."""
        _validate_run_id(run_id)
        with self._lock:
            self._ensure_open()
            row = self._conn.execute(
                "SELECT verdict_json FROM verdicts WHERE run_id = ? AND attempt = ?",
                (run_id, attempt),
            ).fetchone()
        if row is None:
            return None
        return Verdict.model_validate_json(row["verdict_json"])

    def list_verdicts(self, run_id: str) -> list[Verdict]:
        """Return every verdict of a run ordered by attempt number."""
        _validate_run_id(run_id)
        with self._lock:
            self._ensure_open()
            rows = self._conn.execute(
                "SELECT verdict_json FROM verdicts WHERE run_id = ? ORDER BY attempt",
                (run_id,),
            ).fetchall()
        return [Verdict.model_validate_json(row["verdict_json"]) for row in rows]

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
        """Upsert an arbitrary artifact and return its stored metadata.

        ``name`` must be a bare file name (no separators, parent references,
        absolute path or NUL) and may not collide with the canonical artifact
        names written by the record save methods.
        """
        _validate_run_id(run_id)
        _validate_artifact_name(name)
        if name in _RESERVED_ARTIFACTS:
            raise ValueError(
                f"artifact name {name!r} is reserved for a canonical record; "
                "save it through the matching record method"
            )
        data = _as_bytes(content)
        now = _now()
        with self._transaction():
            info = self._upsert_artifact(
                run_id,
                attempt,
                name,
                data,
                kind=kind,
                media_type=media_type,
                now=now,
            )
        return info

    def list_artifacts(self, run_id: str, attempt: int) -> list[ArtifactInfo]:
        """Return metadata for every artifact of an attempt sorted by name."""
        _validate_run_id(run_id)
        with self._lock:
            self._ensure_open()
            rows = self._conn.execute(
                """
                SELECT name, kind, media_type, size_bytes, sha256, created_at
                FROM artifacts
                WHERE run_id = ? AND attempt = ?
                ORDER BY name
                """,
                (run_id, attempt),
            ).fetchall()
        return [
            ArtifactInfo(
                name=row["name"],
                kind=row["kind"],
                media_type=row["media_type"],
                size_bytes=int(row["size_bytes"]),
                sha256=row["sha256"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def read_artifact(self, run_id: str, attempt: int, name: str) -> ArtifactRecord:
        """Return an artifact with its content; raise :class:`RecordNotFound` when missing."""
        _validate_run_id(run_id)
        _validate_artifact_name(name)
        with self._lock:
            self._ensure_open()
            row = self._conn.execute(
                """
                SELECT name, content, kind, media_type, size_bytes, sha256, created_at
                FROM artifacts
                WHERE run_id = ? AND attempt = ? AND name = ?
                """,
                (run_id, attempt, name),
            ).fetchone()
        if row is None:
            raise RecordNotFound(
                f"no artifact {name!r} for run {run_id!r} attempt {attempt}"
            )
        return ArtifactRecord(
            name=row["name"],
            content=bytes(row["content"]),
            kind=row["kind"],
            media_type=row["media_type"],
            size_bytes=int(row["size_bytes"]),
            sha256=row["sha256"],
            created_at=row["created_at"],
        )

    def _upsert_artifact(
        self,
        run_id: str,
        attempt: int,
        name: str,
        data: bytes,
        *,
        kind: str,
        media_type: str,
        now: str,
    ) -> ArtifactInfo:
        """Insert or replace an artifact row inside an open transaction."""
        digest = hashlib.sha256(data).hexdigest()
        self._conn.execute(
            """
            INSERT INTO artifacts (
                run_id, attempt, name, kind, media_type,
                content, sha256, size_bytes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id, attempt, name) DO UPDATE SET
                kind = excluded.kind,
                media_type = excluded.media_type,
                content = excluded.content,
                sha256 = excluded.sha256,
                size_bytes = excluded.size_bytes,
                created_at = excluded.created_at
            """,
            (
                run_id,
                attempt,
                name,
                kind,
                media_type,
                data,
                digest,
                len(data),
                now,
            ),
        )
        return ArtifactInfo(
            name=name,
            kind=kind,
            media_type=media_type,
            size_bytes=len(data),
            sha256=digest,
            created_at=now,
        )


def _now() -> str:
    """Return the current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _as_bytes(content: bytes | str) -> bytes:
    if isinstance(content, str):
        return content.encode("utf-8")
    if isinstance(content, (bytes, bytearray, memoryview)):
        return bytes(content)
    raise ValueError(
        f"artifact content must be bytes or str, got {type(content).__name__}"
    )


def _attempt_from_row(row: sqlite3.Row) -> StoredAttempt:
    return StoredAttempt(
        run_id=row["run_id"],
        attempt=int(row["attempt"]),
        status=row["status"],
        reason=row["reason"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
    )


def _validate_run_id(run_id: str) -> None:
    separators = {os.sep, os.altsep, "/", "\\"}
    if not run_id or run_id in {".", ".."}:
        raise ValueError(f"run_id {run_id!r} is not a usable identifier")
    if "\x00" in run_id or any(
        separator and separator in run_id for separator in separators
    ):
        raise ValueError(
            f"run_id {run_id!r} contains a path separator; it must be one identifier"
        )


def _validate_artifact_name(name: str) -> None:
    separators = {os.sep, os.altsep, "/", "\\"}
    if not name:
        raise ValueError("the artifact name is empty; pass a bare file name")
    if Path(name).is_absolute():
        raise ValueError(
            f"artifact name {name!r} is an absolute path; pass a bare file name"
        )
    if name in {".", ".."} or ".." in Path(name).parts:
        raise ValueError(
            f"artifact name {name!r} contains a parent reference; pass a bare file name"
        )
    if "\x00" in name or any(
        separator and separator in name for separator in separators
    ):
        raise ValueError(
            f"artifact name {name!r} contains a path separator; pass a bare file name"
        )
