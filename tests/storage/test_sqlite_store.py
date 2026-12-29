"""The SQLite store: schema, lifecycle, record round-trips and BLOB artifacts."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from contracts import (
    BuildFailure,
    CheckResult,
    Diagnostic,
    GraphManifest,
    Plan,
    RunReport,
    Rung,
    Task,
    TaskVerdict,
    Verdict,
)
from storage import (
    SCHEMA_VERSION,
    ArtifactInfo,
    ArtifactRecord,
    RecordNotFound,
    SQLiteStore,
    StorageError,
    Store,
    StoredAttempt,
    StoredRun,
)

DB_NAME = "stigmergy.db"


@pytest.fixture
def store(tmp_path: Path) -> SQLiteStore:
    instance = SQLiteStore(tmp_path / DB_NAME)
    try:
        yield instance
    finally:
        instance.close()


def _started(
    store: SQLiteStore,
    run_id: str = "run",
    attempt: int = 1,
    goal: str = "do the work",
) -> None:
    store.start_run(run_id, goal)
    store.start_attempt(run_id, attempt)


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


def _manifest(build_manifest, sample_plan: Plan) -> GraphManifest:
    return build_manifest(
        sample_plan,
        [{"id": "a", "task_id": "1"}, {"id": "b", "task_id": "2"}],
        {"a": {"targets": ["b"]}, "b": {"targets": ["END"]}},
        entry="a",
    )


def _report() -> RunReport:
    return RunReport(
        run_id="run",
        attempt=1,
        outcome="completed",
        summary="the run completed",
        trace=["a", "b"],
        node_outputs={"a": {"summary": "did a"}},
    )


def _verdict(passed: bool = False) -> Verdict:
    status = "done" if passed else "incomplete"
    evidence = ["observed"] if passed else []
    return Verdict(
        passed=passed,
        summary="one task is still incomplete",
        per_task=[
            TaskVerdict(
                task_id="1",
                status=status,
                evidence=list(evidence),
                detail="task 1",
            ),
            TaskVerdict(
                task_id="2",
                status=status,
                evidence=list(evidence),
                detail="task 2",
            ),
        ],
        discrepancies=[],
    )


# ----- protocol and schema -----


def test_sqlite_store_satisfies_the_store_protocol() -> None:
    instance = SQLiteStore(":memory:")
    try:
        assert isinstance(instance, Store)
    finally:
        instance.close()


def test_schema_version_is_recorded_in_pragma_user_version(tmp_path: Path) -> None:
    path = tmp_path / DB_NAME
    instance = SQLiteStore(path)
    try:
        assert instance.schema_version == SCHEMA_VERSION
        assert SCHEMA_VERSION == 1
    finally:
        instance.close()

    with sqlite3.connect(path) as conn:
        raw = int(conn.execute("PRAGMA user_version").fetchone()[0])
    assert raw == SCHEMA_VERSION


def test_reopening_a_file_database_is_idempotent_and_preserves_data(
    tmp_path: Path, sample_plan: Plan
) -> None:
    path = tmp_path / DB_NAME
    first = SQLiteStore(path)
    _started(first, "run-1", 1, goal="persist me")
    first.save_plan("run-1", 1, sample_plan)
    first.save_artifact("run-1", 1, "notes.txt", "hello")
    first.close()

    second = SQLiteStore(path)
    try:
        assert second.schema_version == SCHEMA_VERSION
        assert second.get_goal("run-1") == "persist me"
        assert second.load_plan("run-1", 1) == sample_plan
        assert second.read_artifact("run-1", 1, "notes.txt").content == b"hello"
    finally:
        second.close()


def test_opening_a_database_from_a_newer_schema_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / DB_NAME
    with sqlite3.connect(path) as conn:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")

    with pytest.raises(StorageError):
        SQLiteStore(path)


# ----- run and attempt lifecycle -----


def test_start_run_records_a_running_row_with_the_goal(store: SQLiteStore) -> None:
    store.start_run("run-1", "ship the feature")

    run = store.get_run("run-1")

    assert isinstance(run, StoredRun)
    assert run.run_id == "run-1"
    assert run.goal == "ship the feature"
    assert run.status == "running"
    assert run.reason == ""
    assert run.created_at
    assert run.updated_at
    assert run.finished_at is None
    assert store.get_goal("run-1") == "ship the feature"


def test_get_run_and_get_goal_return_none_for_an_unknown_run(
    store: SQLiteStore,
) -> None:
    assert store.get_run("missing") is None
    assert store.get_goal("missing") is None


def test_start_run_again_updates_the_goal_but_keeps_the_state(
    store: SQLiteStore,
) -> None:
    store.start_run("run-1", "first goal")
    store.finish_run("run-1", "completed", "done")

    store.start_run("run-1", "second goal")

    run = store.get_run("run-1")
    assert run is not None
    assert run.goal == "second goal"
    assert run.status == "completed"
    assert run.reason == "done"


def test_start_attempt_records_a_running_row(store: SQLiteStore) -> None:
    store.start_run("run-1", "goal")
    store.start_attempt("run-1", 1)

    attempt = store.get_attempt("run-1", 1)

    assert isinstance(attempt, StoredAttempt)
    assert attempt.run_id == "run-1"
    assert attempt.attempt == 1
    assert attempt.status == "running"
    assert attempt.reason == ""
    assert attempt.started_at
    assert attempt.finished_at is None
    assert store.get_attempt("run-1", 2) is None


def test_start_attempt_without_a_run_is_rejected_by_the_foreign_key(
    store: SQLiteStore,
) -> None:
    with pytest.raises(StorageError):
        store.start_attempt("never-started", 1)


def test_list_attempts_returns_them_ordered_by_attempt_number(
    store: SQLiteStore,
) -> None:
    store.start_run("run-1", "goal")
    for attempt in (3, 1, 2):
        store.start_attempt("run-1", attempt)

    attempts = store.list_attempts("run-1")

    assert [item.attempt for item in attempts] == [1, 2, 3]
    assert all(item.status == "running" for item in attempts)


@pytest.mark.parametrize(
    "status",
    ["running", "planned", "built", "build_failed", "executed", "passed", "rejected", "failed"],
)
def test_set_attempt_status_accepts_every_valid_status(
    store: SQLiteStore, status: str
) -> None:
    _started(store)

    store.set_attempt_status("run", 1, status, reason="because")

    attempt = store.get_attempt("run", 1)
    assert attempt is not None
    assert attempt.status == status
    assert attempt.reason == "because"


@pytest.mark.parametrize("status", ["planned", "built", "executed", "running"])
def test_non_terminal_attempt_status_does_not_stamp_finished_at(
    store: SQLiteStore, status: str
) -> None:
    _started(store)

    store.set_attempt_status("run", 1, status)

    attempt = store.get_attempt("run", 1)
    assert attempt is not None
    assert attempt.finished_at is None


@pytest.mark.parametrize("status", ["build_failed", "passed", "rejected", "failed"])
def test_terminal_attempt_status_stamps_finished_at(
    store: SQLiteStore, status: str
) -> None:
    _started(store)

    store.set_attempt_status("run", 1, status)

    attempt = store.get_attempt("run", 1)
    assert attempt is not None
    assert attempt.finished_at is not None


def test_set_attempt_status_rejects_an_unknown_status(store: SQLiteStore) -> None:
    _started(store)

    with pytest.raises(ValueError):
        store.set_attempt_status("run", 1, "bogus")


def test_set_attempt_status_on_a_missing_attempt_raises_record_not_found(
    store: SQLiteStore,
) -> None:
    store.start_run("run-1", "goal")

    with pytest.raises(RecordNotFound):
        store.set_attempt_status("run-1", 1, "planned")


def test_record_attempt_error_marks_the_attempt_failed_with_the_detail(
    store: SQLiteStore,
) -> None:
    _started(store)

    store.record_attempt_error("run", 1, "planning failed: boom")

    attempt = store.get_attempt("run", 1)
    assert attempt is not None
    assert attempt.status == "failed"
    assert attempt.reason == "planning failed: boom"
    assert attempt.finished_at is not None


def test_finish_attempt_stamps_finished_at_but_keeps_the_status(
    store: SQLiteStore,
) -> None:
    _started(store)
    store.set_attempt_status("run", 1, "passed")

    store.finish_attempt("run", 1, "the verdict passed")

    attempt = store.get_attempt("run", 1)
    assert attempt is not None
    assert attempt.status == "passed"
    assert attempt.reason == "the verdict passed"
    assert attempt.finished_at is not None


def test_finish_attempt_on_a_missing_attempt_raises_record_not_found(
    store: SQLiteStore,
) -> None:
    store.start_run("run-1", "goal")

    with pytest.raises(RecordNotFound):
        store.finish_attempt("run-1", 1, "done")


@pytest.mark.parametrize("status", ["completed", "failed"])
def test_finish_run_accepts_the_two_final_statuses(
    store: SQLiteStore, status: str
) -> None:
    store.start_run("run-1", "goal")

    store.finish_run("run-1", status, reason="finished because")

    run = store.get_run("run-1")
    assert run is not None
    assert run.status == status
    assert run.reason == "finished because"
    assert run.finished_at is not None


def test_finish_run_rejects_a_non_final_status(store: SQLiteStore) -> None:
    store.start_run("run-1", "goal")

    with pytest.raises(ValueError):
        store.finish_run("run-1", "running")


def test_finish_run_on_a_missing_run_raises_record_not_found(
    store: SQLiteStore,
) -> None:
    with pytest.raises(RecordNotFound):
        store.finish_run("missing", "completed")


@pytest.mark.parametrize("run_id", ["a/b", "a\\b", ".", "..", "", "nul\x00byte"])
def test_unusable_run_ids_are_rejected(store: SQLiteStore, run_id: str) -> None:
    with pytest.raises(ValueError):
        store.start_run(run_id, "goal")


# ----- records: round-trips, ordering, upserts -----


def test_plan_round_trips_tasks_and_sequence(
    store: SQLiteStore, sample_plan: Plan
) -> None:
    _started(store)
    store.save_plan("run", 1, sample_plan)

    loaded = store.load_plan("run", 1)

    assert loaded == sample_plan
    assert [task.id for task in loaded.tasks] == ["1", "2"]
    assert loaded.sequence == ["1", "2"]


def test_load_plan_rebuilds_the_sequence_order(
    store: SQLiteStore, make_plan: Any
) -> None:
    _started(store)
    reordered = Plan(
        description="reordered",
        tasks=[
            Task(id="1", description="one"),
            Task(id="2", description="two"),
        ],
        sequence=["2", "1"],
    )
    store.save_plan("run", 1, reordered)

    loaded = store.load_plan("run", 1)

    assert loaded is not None
    assert loaded.sequence == ["2", "1"]
    assert [task.id for task in loaded.tasks] == ["2", "1"]


def test_load_plan_returns_none_when_absent(store: SQLiteStore) -> None:
    _started(store)
    assert store.load_plan("run", 1) is None


def test_save_plan_is_an_idempotent_upsert(
    store: SQLiteStore, sample_plan: Plan
) -> None:
    _started(store)
    store.save_plan("run", 1, sample_plan)
    updated = sample_plan.model_copy(update={"description": "traduire le café"})

    store.save_plan("run", 1, updated)

    assert store.load_plan("run", 1) == updated
    names = [info.name for info in store.list_artifacts("run", 1)]
    assert names.count("plan.json") == 1


def test_save_plan_mirrors_plan_json_with_utf8_content(
    store: SQLiteStore, sample_plan: Plan
) -> None:
    _started(store)
    plan = sample_plan.model_copy(update={"description": "traduire le café"})

    store.save_plan("run", 1, plan)

    record = store.read_artifact("run", 1, "plan.json")
    text = record.content.decode("utf-8")
    assert "café" in text
    assert Plan.model_validate_json(text) == plan
    assert record.kind == "plan"
    assert record.media_type == "application/json"


def test_source_round_trips_and_mirrors_graph_py(store: SQLiteStore) -> None:
    _started(store)
    source = "# café\ndef build_workflow(plan):\n    return plan\n"

    store.save_source("run", 1, source)

    assert store.load_source("run", 1) == source
    record = store.read_artifact("run", 1, "graph.py")
    assert record.content.decode("utf-8") == source
    assert record.kind == "source"
    assert record.media_type == "text/x-python"


def test_load_source_returns_none_when_absent(store: SQLiteStore) -> None:
    _started(store)
    assert store.load_source("run", 1) is None


def test_save_source_is_an_idempotent_upsert(store: SQLiteStore) -> None:
    _started(store)
    store.save_source("run", 1, "first")
    store.save_source("run", 1, "second")

    assert store.load_source("run", 1) == "second"
    names = [info.name for info in store.list_artifacts("run", 1)]
    assert names.count("graph.py") == 1


def test_checks_round_trip_ordered_results_and_mirror_checks_json(
    store: SQLiteStore,
) -> None:
    _started(store)
    results = [
        CheckResult(rung=Rung.SOURCE, ok=True),
        CheckResult(
            rung=Rung.STRUCTURE,
            ok=False,
            diagnostics=[
                Diagnostic(
                    code="E_TASK_UNCOVERED",
                    message="task not covered",
                    path="graph.py",
                )
            ],
        ),
    ]

    store.save_checks("run", 1, results)

    loaded = store.load_checks("run", 1)
    assert loaded == results
    payload: Any = json.loads(
        store.read_artifact("run", 1, "checks.json").content.decode("utf-8")
    )
    assert [item["rung"] for item in payload] == ["source", "structure"]
    assert [CheckResult.model_validate(item) for item in payload] == results


def test_save_checks_replaces_previous_results(store: SQLiteStore) -> None:
    _started(store)
    store.save_checks(
        "run", 1, [CheckResult(rung=Rung.SOURCE, ok=True), CheckResult(rung=Rung.AUTHOR, ok=True)]
    )

    store.save_checks("run", 1, [CheckResult(rung=Rung.SOURCE, ok=True)])

    assert store.load_checks("run", 1) == [CheckResult(rung=Rung.SOURCE, ok=True)]


def test_load_checks_returns_empty_when_none_saved(store: SQLiteStore) -> None:
    _started(store)
    assert store.load_checks("run", 1) == []


def test_manifest_round_trips_and_mirrors_manifest_json(
    store: SQLiteStore, sample_plan: Plan, build_manifest
) -> None:
    _started(store)
    manifest = _manifest(build_manifest, sample_plan)

    store.save_manifest("run", 1, manifest)

    assert store.load_manifest("run", 1) == manifest
    text = store.read_artifact("run", 1, "manifest.json").content.decode("utf-8")
    assert GraphManifest.model_validate_json(text) == manifest


def test_load_manifest_missing_raises_record_not_found(store: SQLiteStore) -> None:
    _started(store)
    with pytest.raises(RecordNotFound):
        store.load_manifest("run", 1)


def test_save_manifest_is_an_idempotent_upsert(
    store: SQLiteStore, sample_plan: Plan, build_manifest
) -> None:
    _started(store)
    manifest = _manifest(build_manifest, sample_plan)
    store.save_manifest("run", 1, manifest)
    store.save_manifest("run", 1, manifest)

    names = [info.name for info in store.list_artifacts("run", 1)]
    assert names.count("manifest.json") == 1


def test_failure_round_trips_and_mirrors_build_failure_json(
    store: SQLiteStore,
) -> None:
    _started(store)
    failure = _failure()

    store.save_failure("run", 1, failure)

    assert store.load_failure("run", 1) == failure
    text = store.read_artifact("run", 1, "build_failure.json").content.decode("utf-8")
    assert BuildFailure.model_validate_json(text) == failure


def test_load_failure_returns_none_when_absent(store: SQLiteStore) -> None:
    _started(store)
    assert store.load_failure("run", 1) is None


def test_report_round_trips_and_mirrors_report_json(store: SQLiteStore) -> None:
    _started(store)
    report = _report()

    store.save_report("run", 1, report)

    assert store.load_report("run", 1) == report
    text = store.read_artifact("run", 1, "report.json").content.decode("utf-8")
    assert RunReport.model_validate_json(text) == report


def test_load_report_returns_none_when_absent(store: SQLiteStore) -> None:
    _started(store)
    assert store.load_report("run", 1) is None


def test_verdict_round_trips_and_mirrors_verdict_json(store: SQLiteStore) -> None:
    _started(store)
    verdict = _verdict(passed=False)

    store.save_verdict("run", 1, verdict)

    assert store.load_verdict("run", 1) == verdict
    text = store.read_artifact("run", 1, "verdict.json").content.decode("utf-8")
    assert Verdict.model_validate_json(text) == verdict


def test_load_verdict_returns_none_when_absent(store: SQLiteStore) -> None:
    _started(store)
    assert store.load_verdict("run", 1) is None


def test_list_verdicts_returns_all_attempts_ordered_by_attempt(
    store: SQLiteStore,
) -> None:
    store.start_run("run-1", "goal")
    for attempt in (2, 1):
        store.start_attempt("run-1", attempt)
        store.save_verdict(
            "run-1",
            attempt,
            _verdict(passed=False).model_copy(update={"summary": f"attempt {attempt}"}),
        )

    verdicts = store.list_verdicts("run-1")

    assert [verdict.summary for verdict in verdicts] == ["attempt 1", "attempt 2"]


def test_save_verdict_updates_task_statuses_in_the_plan(
    store: SQLiteStore, tmp_path: Path, sample_plan: Plan
) -> None:
    _started(store)
    store.save_plan("run", 1, sample_plan)
    verdict = Verdict(
        passed=False,
        summary="one task failed",
        per_task=[
            TaskVerdict(
                task_id="1",
                status="done",
                evidence=["observed"],
                detail="task 1 done",
            ),
            TaskVerdict(
                task_id="2",
                status="failed",
                evidence=[],
                detail="task 2 failed",
            ),
        ],
        discrepancies=[],
    )

    store.save_verdict("run", 1, verdict)

    with sqlite3.connect(tmp_path / DB_NAME) as conn:
        rows = conn.execute(
            """
            SELECT t.task_key, t.status
            FROM tasks t
            JOIN plans p ON p.plan_id = t.plan_id
            WHERE p.run_id = ? AND p.attempt = ?
            ORDER BY t.position
            """,
            ("run", 1),
        ).fetchall()
    assert rows == [("1", "done"), ("2", "failed")]


def test_records_are_isolated_per_attempt_and_per_run(store: SQLiteStore) -> None:
    store.start_run("run-1", "goal")
    store.start_attempt("run-1", 1)
    store.start_attempt("run-1", 2)
    store.start_run("run-2", "other")
    store.start_attempt("run-2", 1)

    store.save_source("run-1", 1, "attempt one")
    store.save_source("run-1", 2, "attempt two")
    store.save_source("run-2", 1, "other run")

    assert store.load_source("run-1", 1) == "attempt one"
    assert store.load_source("run-1", 2) == "attempt two"
    assert store.load_source("run-2", 1) == "other run"


def test_saving_a_record_for_a_missing_attempt_is_rejected(
    store: SQLiteStore, sample_plan: Plan
) -> None:
    store.start_run("run-1", "goal")

    with pytest.raises(StorageError):
        store.save_plan("run-1", 1, sample_plan)
    with pytest.raises(StorageError):
        store.save_source("run-1", 1, "source")


# ----- artifacts -----


def test_save_artifact_stores_raw_bytes_and_returns_metadata(
    store: SQLiteStore,
) -> None:
    _started(store)
    payload = b"\x00\x01\xffbinary\x00"

    info = store.save_artifact(
        "run", 1, "blob.bin", payload, kind="binary", media_type="application/octet-stream"
    )

    assert isinstance(info, ArtifactInfo)
    assert info.name == "blob.bin"
    assert info.kind == "binary"
    assert info.media_type == "application/octet-stream"
    assert info.size_bytes == len(payload)
    assert info.sha256 == hashlib.sha256(payload).hexdigest()
    record = store.read_artifact("run", 1, "blob.bin")
    assert isinstance(record, ArtifactRecord)
    assert record.content == payload
    assert isinstance(record.content, bytes)
    assert record.sha256 == info.sha256


def test_save_artifact_encodes_str_content_as_utf8(store: SQLiteStore) -> None:
    _started(store)
    text = "café\nline two"

    store.save_artifact("run", 1, "notes.txt", text)

    record = store.read_artifact("run", 1, "notes.txt")
    assert record.content == text.encode("utf-8")
    assert record.size_bytes == len(text.encode("utf-8"))


def test_save_artifact_upserts_the_same_name(store: SQLiteStore) -> None:
    _started(store)
    store.save_artifact("run", 1, "notes.txt", "first")
    store.save_artifact("run", 1, "notes.txt", "second")

    assert store.read_artifact("run", 1, "notes.txt").content == b"second"
    names = [info.name for info in store.list_artifacts("run", 1)]
    assert names == ["notes.txt"]


def test_save_artifact_rejects_unsupported_content_types(
    store: SQLiteStore,
) -> None:
    _started(store)
    with pytest.raises(ValueError):
        store.save_artifact("run", 1, "bad.bin", 123)  # type: ignore[arg-type]


def test_list_artifacts_sorts_by_name_with_size_and_sha(store: SQLiteStore) -> None:
    _started(store)
    store.save_artifact("run", 1, "z.txt", "z-content")
    store.save_artifact("run", 1, "a.txt", "a")

    infos = store.list_artifacts("run", 1)

    assert [info.name for info in infos] == ["a.txt", "z.txt"]
    assert infos[0].size_bytes == 1
    assert infos[0].sha256 == hashlib.sha256(b"a").hexdigest()
    assert infos[1].size_bytes == len(b"z-content")
    assert infos[1].sha256 == hashlib.sha256(b"z-content").hexdigest()


def test_list_artifacts_is_empty_for_an_unknown_attempt(store: SQLiteStore) -> None:
    assert store.list_artifacts("never", 99) == []


def test_read_artifact_missing_raises_record_not_found(store: SQLiteStore) -> None:
    _started(store)
    with pytest.raises(RecordNotFound):
        store.read_artifact("run", 1, "missing.txt")


@pytest.mark.parametrize(
    "name",
    [
        "",
        "/etc/passwd",
        "sub/dir.txt",
        "sub\\dir.txt",
        "..",
        ".",
        "../secret.txt",
        "nul\x00byte",
    ],
)
def test_save_artifact_rejects_invalid_names(store: SQLiteStore, name: str) -> None:
    _started(store)
    with pytest.raises(ValueError):
        store.save_artifact("run", 1, name, "content")


@pytest.mark.parametrize(
    "name",
    ["", "/etc/passwd", "sub/dir.txt", "..", "../secret.txt", "nul\x00byte"],
)
def test_read_artifact_rejects_invalid_names(store: SQLiteStore, name: str) -> None:
    _started(store)
    with pytest.raises(ValueError):
        store.read_artifact("run", 1, name)


@pytest.mark.parametrize(
    "name",
    [
        "plan.json",
        "graph.py",
        "checks.json",
        "manifest.json",
        "build_failure.json",
        "report.json",
        "verdict.json",
    ],
)
def test_canonical_artifact_names_are_reserved(store: SQLiteStore, name: str) -> None:
    _started(store)
    with pytest.raises(ValueError):
        store.save_artifact("run", 1, name, "{}")


def test_artifacts_are_stored_in_sqlite_and_survive_reopening(
    tmp_path: Path,
) -> None:
    path = tmp_path / DB_NAME
    first = SQLiteStore(path)
    _started(first)
    first.save_artifact("run", 1, "notes.txt", "stored in a blob")
    first.close()

    # No artifact payload was written as a separate file next to the database.
    files = sorted(item.name for item in tmp_path.iterdir())
    assert set(files) <= {DB_NAME, f"{DB_NAME}-wal", f"{DB_NAME}-shm"}

    second = SQLiteStore(path)
    try:
        assert second.read_artifact("run", 1, "notes.txt").content == b"stored in a blob"
    finally:
        second.close()


def test_artifacts_are_isolated_across_attempts(store: SQLiteStore) -> None:
    store.start_run("run-1", "goal")
    store.start_attempt("run-1", 1)
    store.start_attempt("run-1", 2)
    store.save_artifact("run-1", 1, "only-one.txt", "one")

    assert [info.name for info in store.list_artifacts("run-1", 1)] == ["only-one.txt"]
    assert store.list_artifacts("run-1", 2) == []
    with pytest.raises(RecordNotFound):
        store.read_artifact("run-1", 2, "only-one.txt")


# ----- closed store -----


def test_a_closed_store_rejects_further_operations(tmp_path: Path) -> None:
    instance = SQLiteStore(tmp_path / DB_NAME)
    instance.close()
    instance.close()  # closing twice is harmless

    with pytest.raises(StorageError):
        instance.start_run("run-1", "goal")
    with pytest.raises(StorageError):
        instance.list_artifacts("run-1", 1)
