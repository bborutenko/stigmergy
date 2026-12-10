"""A file-based artifact store for one build attempt.

Every write is deterministic: the same run, attempt and artifact always land on
the same path with the same file name, so a session can be replayed and the
files inspected by hand. Models are written with ``model_dump_json(indent=2)``
and everything is UTF-8, so the artifacts diff cleanly.

``run_id`` is a single path component. It is rejected if it could escape the
artifact root: no separators, no ``.`` or ``..``, no NUL.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from pydantic import BaseModel

from contracts import BuildFailure, CheckResult, GraphManifest, Plan, RunReport, Verdict

DEFAULT_ARTIFACT_ROOT = Path(".stigmergy/runs")

_PLAN_FILE = "plan.json"
_SOURCE_FILE = "graph.py"
_CHECKS_FILE = "checks.json"
_MANIFEST_FILE = "manifest.json"
_FAILURE_FILE = "build_failure.json"
_REPORT_FILE = "report.json"
_VERDICT_FILE = "verdict.json"


class ArtifactStore:
    """Writes one build attempt's artifacts under ``root/<run_id>/attempt_<n>``."""

    def __init__(self, root: Path) -> None:
        self._root = root

    @property
    def root(self) -> Path:
        """The directory all runs live under."""
        return self._root

    def attempt_dir(self, run_id: str, attempt: int) -> Path:
        """Create and return the attempt directory."""
        _validate_run_id(run_id)
        path = self._root / run_id / f"attempt_{attempt}"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def save_plan(self, run_id: str, attempt: int, plan: Plan) -> Path:
        """Write the plan the attempt was built from."""
        return self._write_model(run_id, attempt, _PLAN_FILE, plan)

    def save_source(self, run_id: str, attempt: int, source: str) -> Path:
        """Write the authored ``graph.py``."""
        path = self.attempt_dir(run_id, attempt) / _SOURCE_FILE
        path.write_text(source, encoding="utf-8")
        return path

    def save_checks(
        self, run_id: str, attempt: int, results: list[CheckResult]
    ) -> Path:
        """Write every check result produced during the attempt, in order."""
        path = self.attempt_dir(run_id, attempt) / _CHECKS_FILE
        payload = [result.model_dump(mode="json") for result in results]
        path.write_text(_json(payload), encoding="utf-8")
        return path

    def save_manifest(
        self, run_id: str, attempt: int, manifest: GraphManifest
    ) -> Path:
        """Write the accepted compiled manifest."""
        return self._write_model(run_id, attempt, _MANIFEST_FILE, manifest)

    def save_failure(
        self, run_id: str, attempt: int, failure: BuildFailure
    ) -> Path:
        """Write why the attempt stopped without an accepted graph."""
        return self._write_model(run_id, attempt, _FAILURE_FILE, failure)

    def load_manifest(self, run_id: str, attempt: int) -> GraphManifest:
        """Read the manifest an accepted attempt wrote.

        Only an accepted attempt has one, so a missing file is a broken
        invariant of the caller, not a recoverable state: it raises instead of
        returning a default.
        """
        path = self.attempt_dir(run_id, attempt) / _MANIFEST_FILE
        return GraphManifest.model_validate_json(path.read_text(encoding="utf-8"))

    def save_report(self, run_id: str, attempt: int, report: RunReport) -> Path:
        """Write what this attempt's dynamic-graph run produced."""
        return self._write_model(run_id, attempt, _REPORT_FILE, report)

    def save_verdict(self, run_id: str, attempt: int, verdict: Verdict) -> Path:
        """Write the Judger's verdict for this attempt."""
        return self._write_model(run_id, attempt, _VERDICT_FILE, verdict)

    def _write_model(
        self, run_id: str, attempt: int, name: str, model: BaseModel
    ) -> Path:
        path = self.attempt_dir(run_id, attempt) / name
        path.write_text(model.model_dump_json(indent=2) + "\n", encoding="utf-8")
        return path


def _validate_run_id(run_id: str) -> None:
    separators = {os.sep, os.altsep, "/", "\\"}
    if not run_id or run_id in {".", ".."}:
        raise ValueError(f"run_id {run_id!r} is not a usable directory name")
    if "\x00" in run_id or any(separator and separator in run_id for separator in separators):
        raise ValueError(
            f"run_id {run_id!r} contains a path separator; it must be one directory name"
        )


def _json(payload: object) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
