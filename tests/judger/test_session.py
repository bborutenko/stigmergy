"""The Judger session: a read-only JSON view of one run attempt's plan and files."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from contracts import Discrepancy, Plan, TaskVerdict, Verdict
from judger import MAX_ARTIFACT_CHARS, JudgerSession
from storage import SQLiteStore


def _store(run_id: str = "run", attempt: int = 1) -> SQLiteStore:
    store = SQLiteStore(":memory:")
    store.start_run(run_id, "test goal")
    store.start_attempt(run_id, attempt)
    return store


def _session(
    tmp_path: Path,
    plan: Plan,
    *,
    run_id: str = "run",
    attempt: int = 1,
) -> JudgerSession:
    return JudgerSession(
        plan=plan,
        run_id=run_id,
        attempt=attempt,
        store=_store(run_id, attempt),
    )


def _done(task_id: str) -> TaskVerdict:
    return TaskVerdict(
        task_id=task_id,
        status="done",
        evidence=[f"src/{task_id}.py exists"],
        detail=f"task {task_id} verified",
    )


def _verdict(per_task: list[TaskVerdict], **overrides: object) -> Verdict:
    payload: dict[str, object] = {
        "passed": all(task.status == "done" for task in per_task),
        "summary": "judgement",
        "per_task": per_task,
        "discrepancies": [],
    }
    payload.update(overrides)
    return Verdict(**payload)


# ----- constructor attributes -----


def test_constructor_arguments_are_readable_plain_attributes(
    tmp_path: Path, sample_plan: Plan
) -> None:
    store = _store("run-7", 3)

    session = JudgerSession(
        plan=sample_plan, run_id="run-7", attempt=3, store=store
    )

    assert session.plan is sample_plan
    assert session.run_id == "run-7"
    assert session.attempt == 3
    assert session.store is store


# ----- read_plan -----


def test_read_plan_round_trips_the_plan_json(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan)

    payload = json.loads(session.read_plan())

    assert payload == sample_plan.model_dump(mode="json")
    assert payload["sequence"] == ["1", "2"]


# ----- list_artifacts -----


def test_list_artifacts_lists_only_stored_artifacts_and_sorts_them(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan)
    session.store.save_artifact("run", 1, "z.txt", "z")
    session.store.save_artifact("run", 1, "a.txt", "a")

    payload = json.loads(session.list_artifacts())

    assert payload == {"ok": True, "files": ["a.txt", "z.txt"]}


def test_list_artifacts_reports_an_empty_attempt(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan, run_id="fresh", attempt=2)

    payload = json.loads(session.list_artifacts())

    assert payload == {"ok": True, "files": []}


# ----- read_artifact -----


def test_read_artifact_returns_the_file_content(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan)
    session.store.save_artifact("run", 1, "notes.txt", "hello world")

    payload = json.loads(session.read_artifact("notes.txt"))

    assert payload == {
        "ok": True,
        "name": "notes.txt",
        "content": "hello world",
        "truncated": False,
        "total_chars": 11,
    }


def test_read_artifact_truncates_at_twenty_thousand_chars(
    tmp_path: Path, sample_plan: Plan
) -> None:
    # The literal the model is told about, asserted so a change is visible.
    assert MAX_ARTIFACT_CHARS == 20_000

    session = _session(tmp_path, sample_plan)
    text = "a" * (MAX_ARTIFACT_CHARS + 500)
    session.store.save_artifact("run", 1, "big.log", text)

    payload = json.loads(session.read_artifact("big.log"))

    assert payload["ok"] is True
    assert payload["truncated"] is True
    assert len(payload["content"]) == MAX_ARTIFACT_CHARS
    assert payload["content"] == text[:MAX_ARTIFACT_CHARS]
    assert payload["total_chars"] == len(text)


@pytest.mark.parametrize(
    "name",
    [
        "",
        "/etc/passwd",
        "../secret.txt",
        "..",
        ".",
        "sub/dir.txt",
        "sub\\dir.txt",
        "nul\x00byte",
    ],
)
def test_read_artifact_rejects_escaping_or_non_bare_names(
    tmp_path: Path, sample_plan: Plan, name: str
) -> None:
    session = _session(tmp_path, sample_plan)

    payload = json.loads(session.read_artifact(name))

    assert payload["ok"] is False
    assert payload["error"] == "invalid_artifact_name"


def test_read_artifact_missing_file_reports_the_available_names(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan)
    session.store.save_artifact("run", 1, "notes.txt", "notes")
    session.store.save_artifact("run", 1, "log.txt", "log")

    payload = json.loads(session.read_artifact("missing.txt"))

    assert payload["ok"] is False
    assert payload["error"] == "artifact_not_found"
    assert payload["available"] == ["log.txt", "notes.txt"]
    assert "missing.txt" in payload["detail"]


# ----- coverage_errors -----


def test_coverage_is_empty_for_a_complete_verdict(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan)

    errors = session.coverage_errors(_verdict([_done("1"), _done("2")]))

    assert errors == []


def test_coverage_reports_a_missing_plan_task(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan)

    errors = session.coverage_errors(_verdict([_done("1")]))

    assert len(errors) == 1
    assert "'2'" in errors[0]
    assert "was not judged" in errors[0]


def test_coverage_collapses_a_duplicate_task_id(
    tmp_path: Path, sample_plan: Plan
) -> None:
    # The Verdict contract rejects repeated task ids at construction, so a
    # duplicate can only reach the session through an unvalidated model. The
    # session checks presence (a set), not multiplicity.
    session = _session(tmp_path, sample_plan)
    verdict = Verdict.model_construct(
        passed=False,
        summary="bypassed validation",
        per_task=[_done("1"), _done("1"), _done("2")],
        discrepancies=[],
    )

    errors = session.coverage_errors(verdict)

    assert errors == []


def test_coverage_reports_an_unknown_task_id(
    tmp_path: Path, sample_plan: Plan
) -> None:
    session = _session(tmp_path, sample_plan)

    errors = session.coverage_errors(
        _verdict(
            [_done("1"), _done("2"), _done("ghost")],
            passed=False,
            discrepancies=[
                Discrepancy(task_id="ghost", kind="incomplete", detail="not planned")
            ],
        )
    )

    assert len(errors) == 1
    assert "unknown task ids" in errors[0]
    assert "'ghost'" in errors[0]
