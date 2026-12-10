"""The artifact store: deterministic paths, safe run ids, round-tripping files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from contracts import (
    BuildFailure,
    CheckResult,
    GraphManifest,
    Plan,
    RunReport,
    Rung,
    Verdict,
)
from storage import DEFAULT_ARTIFACT_ROOT, ArtifactStore


@pytest.fixture
def store(tmp_path: Path) -> ArtifactStore:
    return ArtifactStore(tmp_path / "runs")


def _failure() -> BuildFailure:
    return BuildFailure(
        reason="not_accepted",
        attempt=1,
        repairs=2,
        source_sha256="a" * 64,
        rung=Rung.STRUCTURE,
        codes=["E_TASK_UNCOVERED"],
        detail="a plan task was not claimed by any node",
    )


def test_default_artifact_root_is_relative_to_the_project() -> None:
    assert DEFAULT_ARTIFACT_ROOT == Path(".stigmergy/runs")


def test_attempt_dir_creates_root_run_attempt(store: ArtifactStore) -> None:
    path = store.attempt_dir("run-1", 3)
    assert path == store.root / "run-1" / "attempt_3"
    assert path.is_dir()


@pytest.mark.parametrize("run_id", ["a/b", "a\\b", ".", "..", ""])
def test_attempt_dir_rejects_unusable_run_ids(
    store: ArtifactStore, run_id: str
) -> None:
    with pytest.raises(ValueError):
        store.attempt_dir(run_id, 1)


def test_attempt_dir_is_idempotent(store: ArtifactStore) -> None:
    first = store.attempt_dir("run-1", 1)
    second = store.attempt_dir("run-1", 1)
    assert first == second
    assert first.is_dir()


def test_save_plan_round_trips_utf8_json(
    store: ArtifactStore, sample_plan: Plan
) -> None:
    plan = sample_plan.model_copy(update={"description": "traduire le café"})
    path = store.save_plan("run", 1, plan)
    assert path.name == "plan.json"
    text = path.read_text(encoding="utf-8")
    assert "café" in text
    assert Plan.model_validate_json(text) == plan


def test_save_source_writes_utf8_text(store: ArtifactStore) -> None:
    source = "# café\ndef build_workflow(plan):\n    return plan\n"
    path = store.save_source("run", 1, source)
    assert path.name == "graph.py"
    assert path.read_text(encoding="utf-8") == source


def test_save_checks_round_trips_ordered_results(store: ArtifactStore) -> None:
    results = [
        CheckResult(rung=Rung.SOURCE, ok=True),
        CheckResult(
            rung=Rung.STRUCTURE,
            ok=False,
            diagnostics=[],
        ),
    ]
    path = store.save_checks("run", 1, results)
    assert path.name == "checks.json"
    payload: Any = json.loads(path.read_text(encoding="utf-8"))
    assert [item["rung"] for item in payload] == ["source", "structure"]
    assert [CheckResult.model_validate(item) for item in payload] == results


def test_save_manifest_round_trips_json(
    store: ArtifactStore, sample_plan: Plan, build_manifest
) -> None:
    manifest: GraphManifest = build_manifest(
        sample_plan,
        [{"id": "a", "task_id": "1"}, {"id": "b", "task_id": "2"}],
        {"a": {"targets": ["b"]}, "b": {"targets": ["END"]}},
        entry="a",
    )
    path = store.save_manifest("run", 1, manifest)
    assert path.name == "manifest.json"
    text = path.read_text(encoding="utf-8")
    assert GraphManifest.model_validate_json(text) == manifest


def test_save_failure_round_trips_json(store: ArtifactStore) -> None:
    failure = _failure()
    path = store.save_failure("run", 1, failure)
    assert path.name == "build_failure.json"
    text = path.read_text(encoding="utf-8")
    assert BuildFailure.model_validate_json(text) == failure


def test_save_report_round_trips_json(store: ArtifactStore) -> None:
    report = RunReport(
        run_id="run",
        attempt=1,
        outcome="completed",
        summary="the run completed",
        trace=["a", "b"],
        node_outputs={"a": {"summary": "did a"}},
    )

    path = store.save_report("run", 1, report)

    assert path.name == "report.json"
    assert RunReport.model_validate_json(path.read_text(encoding="utf-8")) == report


def test_save_verdict_round_trips_json(store: ArtifactStore) -> None:
    verdict = Verdict(
        passed=False,
        summary="one task is still incomplete",
        per_task=[],
        discrepancies=[],
    )

    path = store.save_verdict("run", 1, verdict)

    assert path.name == "verdict.json"
    assert Verdict.model_validate_json(path.read_text(encoding="utf-8")) == verdict


def test_load_manifest_round_trips_a_saved_manifest(
    store: ArtifactStore, sample_plan: Plan, build_manifest
) -> None:
    manifest: GraphManifest = build_manifest(
        sample_plan,
        [{"id": "a", "task_id": "1"}, {"id": "b", "task_id": "2"}],
        {"a": {"targets": ["b"]}, "b": {"targets": ["END"]}},
        entry="a",
    )
    store.save_manifest("run", 2, manifest)

    assert store.load_manifest("run", 2) == manifest


def test_load_manifest_on_a_missing_file_raises(store: ArtifactStore) -> None:
    with pytest.raises(FileNotFoundError):
        store.load_manifest("never-written", 1)
