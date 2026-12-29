"""The verification ladder: source checks and the end-to-end dry run."""

from __future__ import annotations

from pathlib import Path

from graph.dynamic import (
    MAX_SOURCE_CHARS,
    FakeNodeFactory,
    check_source,
    run_ladder,
)
from contracts import Plan, Rung

VALID_SOURCE = """\
from contracts import NodeBudget, Plan
from workflow import END, Workflow


def build_workflow(plan: Plan) -> Workflow:
    workflow = Workflow(plan)
    first, second = plan.sequence
    budget = NodeBudget(max_steps=1, max_input_tokens=10, max_output_tokens=5)
    a = workflow.node("a", task_id=first, instructions="do a", budget=budget)
    b = workflow.node("b", task_id=second, instructions="do b", budget=budget)
    workflow.entry(a)
    workflow.route(a, [b])
    workflow.route(b, [END])
    return workflow
"""


def _codes(source: str) -> list[str]:
    result = check_source(source)
    return [diagnostic.code for diagnostic in result.diagnostics]


def test_check_source_accepts_valid_source() -> None:
    result = check_source(VALID_SOURCE)
    assert result.ok is True
    assert result.diagnostics == []
    assert result.rung == Rung.SOURCE


def test_check_source_rejects_syntax_error() -> None:
    result = check_source("def build_workflow(plan)\n    pass\n")
    assert result.ok is False
    assert [diagnostic.code for diagnostic in result.diagnostics] == ["E_SYNTAX"]


def test_check_source_rejects_denied_import() -> None:
    source = "import os\n\n\ndef build_workflow(plan):\n    pass\n"
    assert "E_IMPORT_DENIED" in _codes(source)


def test_check_source_requires_entrypoint() -> None:
    assert "E_ENTRYPOINT" in _codes("value = 1\n")


def test_check_source_rejects_oversized_source() -> None:
    source = "def build_workflow(plan):\n    pass\n" + ("# pad\n" * MAX_SOURCE_CHARS)
    result = check_source(source)
    assert result.ok is False
    assert [diagnostic.code for diagnostic in result.diagnostics] == [
        "E_SOURCE_TOO_LARGE"
    ]


def test_run_ladder_dry_run_happy_path(
    tmp_path: Path, sample_plan: Plan, make_result
) -> None:
    factory = FakeNodeFactory(
        {
            "a": [make_result("b", summary="a done")],
            "b": [make_result("END", summary="b done")],
        }
    )

    result = run_ladder(
        source=VALID_SOURCE,
        plan=sample_plan,
        workspace=tmp_path,
        rung=Rung.DRY_RUN,
        timeout_s=10.0,
        factory=factory,
        recursion_limit=20,
    )

    assert result.ok is True, result.diagnostics
    assert result.rung == Rung.DRY_RUN
    assert result.manifest is not None
    assert result.trace == ["a", "b"]
