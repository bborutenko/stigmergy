"""One judging pass: the read-only view the Judger validates a run through.

A session holds the plan a run was supposed to execute and the artifact
directory the attempt left on disk. It is the Judger's only way to look at that
attempt: it can read the plan and the artifacts, and it can check that a
verdict covers the whole plan. It never writes, never runs a check and never
calls a model.

Every method returns a JSON string. A bad artifact name or a missing file comes
back as ``{"ok": false, ...}`` rather than an exception, because the caller is
an agent loop that must keep running.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from contracts import Plan, Verdict
from storage import ArtifactStore

# Artifact contents are truncated to this many characters so a large log or
# source file cannot flood the model's context window.
MAX_ARTIFACT_CHARS = 20_000


class JudgerSession:
    """The plan and the on-disk artifacts of one run attempt, read-only."""

    def __init__(
        self,
        *,
        plan: Plan,
        run_id: str,
        attempt: int,
        store: ArtifactStore,
    ) -> None:
        """Bind the session to one attempt.

        ``plan`` is the plan the attempt was supposed to execute; ``run_id`` and
        ``attempt`` identify the attempt and name its artifact directory;
        ``store`` is the artifact store that directory lives under. These
        attributes are read-only by convention: treat them as fixed for the
        life of the session and do not reassign them.
        """
        self.plan = plan
        self.run_id = run_id
        self.attempt = attempt
        self.store = store

    def read_plan(self) -> str:
        """Return the plan this run was supposed to execute, as pretty JSON."""
        return self.plan.model_dump_json(indent=2)

    def list_artifacts(self) -> str:
        """Return the file names present in this attempt's artifact directory."""
        directory = self.store.attempt_dir(self.run_id, self.attempt)
        files = sorted(entry.name for entry in directory.iterdir() if entry.is_file())
        return _json({"ok": True, "directory": str(directory), "files": files})

    def read_artifact(self, name: str) -> str:
        """Return one artifact file from this attempt, as JSON.

        ``name`` is a bare file name from ``list_artifacts``. Absolute paths,
        path separators and ``..`` are rejected, so a name can never escape the
        attempt directory. Content longer than ``MAX_ARTIFACT_CHARS`` is
        truncated and the result says so.
        """
        rejection = _artifact_name_error(name)
        if rejection is not None:
            return _error("invalid_artifact_name", rejection)

        directory = self.store.attempt_dir(self.run_id, self.attempt)
        path = directory / name
        if not path.is_file():
            available = sorted(
                entry.name for entry in directory.iterdir() if entry.is_file()
            )
            return _error(
                "artifact_not_found",
                f"{name!r} is not a file in {directory}",
                available=available,
            )

        text = path.read_text(encoding="utf-8", errors="replace")
        if len(text) > MAX_ARTIFACT_CHARS:
            return _json(
                {
                    "ok": True,
                    "name": name,
                    "content": text[:MAX_ARTIFACT_CHARS],
                    "truncated": True,
                    "total_chars": len(text),
                }
            )
        return _json(
            {
                "ok": True,
                "name": name,
                "content": text,
                "truncated": False,
                "total_chars": len(text),
            }
        )

    def coverage_errors(self, verdict: Verdict) -> list[str]:
        """Return what ``verdict`` fails to cover, as human-readable messages.

        An empty list means every plan task id appears in ``verdict.per_task``
        and no verdict names a task the plan does not contain. ``Verdict``
        already rejects a repeated task id, so presence is the only remaining
        question.
        """
        plan_ids = [task.id for task in self.plan.tasks]
        judged_ids = {task.task_id for task in verdict.per_task}

        errors = [
            f"plan task {task_id!r} was not judged; add a TaskVerdict for it"
            for task_id in plan_ids
            if task_id not in judged_ids
        ]
        unknown = sorted(judged_ids - set(plan_ids))
        if unknown:
            errors.append(
                f"verdict judges unknown task ids {unknown}; the plan has {plan_ids}"
            )
        return errors


def _artifact_name_error(name: str) -> str | None:
    """Return why ``name`` is not a usable artifact file name, or ``None``."""
    separators = {os.sep, os.altsep, "/", "\\"}
    if not name:
        return "the artifact name is empty; pass a file name from list_artifacts"
    if Path(name).is_absolute():
        return (
            f"artifact name {name!r} is an absolute path; pass a bare file name "
            "from list_artifacts"
        )
    if name in {".", ".."} or ".." in Path(name).parts:
        return (
            f"artifact name {name!r} contains a parent reference; pass a bare "
            "file name from list_artifacts"
        )
    if "\x00" in name or any(
        separator and separator in name for separator in separators
    ):
        return (
            f"artifact name {name!r} contains a path separator; pass a bare file "
            "name from list_artifacts"
        )
    return None


def _json(payload: object) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False)


def _error(code: str, detail: str, **extra: object) -> str:
    return json.dumps({"ok": False, "error": code, "detail": detail, **extra})
