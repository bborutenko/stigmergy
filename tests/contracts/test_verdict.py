"""The Verdict contract: evidence-based task results and a consistent pass flag."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from contracts import Discrepancy, TaskVerdict, Verdict


def _task(task_id: str, status: str = "done") -> dict[str, object]:
    return {
        "task_id": task_id,
        "status": status,
        "evidence": ["src/module.py defines the thing"] if status == "done" else [],
        "detail": f"task {task_id} was checked against the real files",
    }


def _discrepancy(task_id: str, kind: str = "incomplete") -> dict[str, object]:
    return {
        "task_id": task_id,
        "kind": kind,
        "detail": f"task {task_id} is missing required work",
    }


def _verdict(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "passed": True,
        "summary": "the whole plan was executed and verified",
        "per_task": [_task("1"), _task("2")],
        "discrepancies": [],
    }
    payload.update(overrides)
    return payload


def test_the_five_verdict_names_are_importable_from_contracts() -> None:
    # The module and the package must expose the same objects, not copies.
    from contracts.verdict import Discrepancy as DiscrepancyFromModule
    from contracts.verdict import TaskVerdict as TaskVerdictFromModule
    from contracts.verdict import Verdict as VerdictFromModule

    assert Discrepancy is DiscrepancyFromModule
    assert TaskVerdict is TaskVerdictFromModule
    assert Verdict is VerdictFromModule


def test_a_fully_done_verdict_passes() -> None:
    verdict = Verdict(**_verdict())

    assert verdict.passed is True
    assert [task.status for task in verdict.per_task] == ["done", "done"]
    assert verdict.discrepancies == []


def test_a_done_task_with_empty_evidence_is_rejected() -> None:
    with pytest.raises(ValidationError) as excinfo:
        TaskVerdict(
            task_id="1",
            status="done",
            evidence=[],
            detail="the run says it is done",
        )

    assert "'1'" in str(excinfo.value)
    assert "no evidence" in str(excinfo.value)


def test_done_with_empty_evidence_is_rejected_inside_a_verdict() -> None:
    with pytest.raises(ValidationError) as excinfo:
        Verdict(**_verdict(per_task=[_task("1"), _task("2", status="done") | {"evidence": []}]))

    assert "no evidence" in str(excinfo.value)


@pytest.mark.parametrize("status", ["incomplete", "failed"])
def test_passed_true_with_a_non_done_task_is_rejected(status: str) -> None:
    with pytest.raises(ValidationError) as excinfo:
        Verdict(**_verdict(per_task=[_task("1"), _task("2", status=status)]))

    message = str(excinfo.value)
    assert "passed is True" in message
    assert "'2'" in message


def test_passed_true_with_a_discrepancy_is_rejected() -> None:
    with pytest.raises(ValidationError) as excinfo:
        Verdict(**_verdict(discrepancies=[_discrepancy("2")]))

    message = str(excinfo.value)
    assert "passed is True" in message
    assert "discrepancies" in message
    assert "'2'" in message


def test_duplicate_task_ids_in_per_task_are_rejected() -> None:
    with pytest.raises(ValidationError) as excinfo:
        Verdict(**_verdict(per_task=[_task("1"), _task("1"), _task("2")]))

    assert "more than once" in str(excinfo.value)
    assert "'1'" in str(excinfo.value)


def test_a_valid_failing_verdict_is_accepted() -> None:
    verdict = Verdict(
        **_verdict(
            passed=False,
            summary="task 2 was not completed",
            per_task=[_task("1"), _task("2", status="incomplete")],
            discrepancies=[_discrepancy("2", kind="evidence_missing")],
        )
    )

    assert verdict.passed is False
    assert verdict.per_task[1].status == "incomplete"
    assert verdict.discrepancies[0].kind == "evidence_missing"
