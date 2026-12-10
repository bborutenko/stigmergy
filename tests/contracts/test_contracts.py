"""Contract tests: the pure pydantic types shared across the system."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from contracts import (
    GENERAL_ENVELOPE,
    CheckResult,
    GraphManifest,
    NodeBudget,
    NodeManifest,
    NodeResult,
    Plan,
    RouteManifest,
    Rung,
    Task,
)

SRC = Path(__file__).resolve().parents[2] / "src"


def test_importing_contracts_is_framework_free() -> None:
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(SRC)!r})\n"
        "import contracts\n"
        "banned = ('langchain', 'langgraph', 'deepagents', 'settings')\n"
        "loaded = [name for name in sys.modules if name.split('.')[0] in banned]\n"
        "assert not loaded, loaded\n"
        "assert 'config.settings' not in sys.modules, 'settings was imported'\n"
        "import os\n"
        "assert not any(k.endswith('_API_KEY') for k in os.environ), 'API key leaked'\n"
        "print('ok')\n"
    )
    env = {"PATH": "/usr/bin:/bin"}  # deliberately no API_KEY at all
    completed = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "ok"


def test_plan_accepts_a_valid_sequence() -> None:
    plan = Plan(
        description="desc",
        tasks=[Task(id="a", description="do a"), Task(id="b", description="do b")],
        sequence=["a", "b"],
    )
    assert plan.sequence == ["a", "b"]


@pytest.mark.parametrize(
    ("tasks", "sequence", "fragment"),
    [
        ([("a",), ("a",)], ["a"], "duplicate task ids"),
        ([("a",), ("b",)], ["a", "a"], "sequence repeats task ids"),
        ([("a",), ("b",)], ["a"], "missing task ids"),
        ([("a",), ("b",)], ["a", "b", "ghost"], "unknown task ids"),
    ],
)
def test_plan_rejects_invalid_sequences(
    tasks: list[tuple[str, ...]], sequence: list[str], fragment: str
) -> None:
    with pytest.raises(ValidationError) as excinfo:
        Plan(
            description="desc",
            tasks=[Task(id=task[0], description="d") for task in tasks],
            sequence=sequence,
        )
    assert fragment in str(excinfo.value)


def test_plan_duplicate_error_names_the_ids() -> None:
    with pytest.raises(ValidationError) as excinfo:
        Plan(
            description="desc",
            tasks=[Task(id="a", description="d"), Task(id="b", description="d")],
            sequence=["a", "a"],
        )
    assert "'a'" in str(excinfo.value)


def test_task_default_lists_are_independent() -> None:
    first = Task(id="a", description="d")
    second = Task(id="b", description="d")
    first.relevant_files.append("x.py")
    first.tools.append("grep")
    assert second.relevant_files == []
    assert second.tools == []


def test_node_result_required_fields_and_problem_default() -> None:
    assert set(NodeResult.model_fields) == {"summary", "next_node", "reason", "problem"}
    assert NodeResult.model_fields["problem"].is_required() is False
    result = NodeResult(summary="s", next_node="END", reason="r")
    assert result.problem is None


@pytest.mark.parametrize("field", ["max_steps", "max_input_tokens", "max_output_tokens"])
@pytest.mark.parametrize("value", [0, -1, -100])
def test_node_budget_fields_must_be_positive(field: str, value: int) -> None:
    kwargs = {"max_steps": 1, "max_input_tokens": 1, "max_output_tokens": 1}
    kwargs[field] = value
    with pytest.raises(ValidationError):
        NodeBudget(**kwargs)


def test_graph_manifest_round_trips_including_output_schema() -> None:
    manifest = GraphManifest(
        schema_version=1,
        compiler_version="1",
        plan_sha256="0" * 64,
        entry="a",
        nodes=[
            NodeManifest(
                id="a",
                task_id="1",
                skills=["read_file"],
                instructions="do it",
                output_schema={"type": "object", "properties": {"nested": {"type": "string"}}},
                budget=NodeBudget(max_steps=1, max_input_tokens=2, max_output_tokens=3),
            )
        ],
        routes=[
            RouteManifest(src="a", targets=["END"], max_iterations=1, on_exhausted="END")
        ],
        budget=NodeBudget(max_steps=1, max_input_tokens=2, max_output_tokens=3),
    )
    dump = manifest.model_dump()
    restored = GraphManifest(**dump)
    assert restored == manifest
    assert restored.nodes[0].output_schema == {
        "type": "object",
        "properties": {"nested": {"type": "string"}},
    }


def test_general_envelope_exact_contents() -> None:
    assert GENERAL_ENVELOPE == frozenset(
        {
            "ls",
            "read_file",
            "write_file",
            "edit_file",
            "glob",
            "grep",
            "search",
            "fetch_url",
            "run_query",
        }
    )
    assert "execute" not in GENERAL_ENVELOPE
    assert "delete" not in GENERAL_ENVELOPE


def test_rung_values() -> None:
    assert [member.value for member in Rung] == [
        "source",
        "author",
        "structure",
        "compile",
        "dry_run",
    ]


def test_check_result_defaults() -> None:
    result = CheckResult(rung=Rung.SOURCE, ok=True)
    assert result.diagnostics == []
    assert result.manifest is None
    assert result.trace == []
    assert result.duration_ms == 0
