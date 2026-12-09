"""The node prompt is the handoff: task, instructions, routing, predecessors."""

from __future__ import annotations

from builder import BUILDER_SYSTEM_PROMPT, build_node_prompt
from contracts import NodeBudget, NodeManifest, NodeResult, RouteManifest, Task


def _node() -> NodeManifest:
    return NodeManifest(
        id="write",
        task_id="1",
        skills=["read_file"],
        instructions="Write the patch.",
        output_schema=NodeResult.model_json_schema(),
        budget=NodeBudget(max_steps=1, max_input_tokens=1, max_output_tokens=1),
    )


def _route() -> RouteManifest:
    return RouteManifest(
        src="write",
        targets=["review", "END"],
        max_iterations=1,
        on_exhausted="END",
    )


def test_prompt_carries_task_instructions_and_files() -> None:
    task = Task(
        id="1",
        description="Implement the parser.",
        relevant_files=["src/parser.py", "docs/parser.md"],
        tools=["read_file"],
    )
    prompt = build_node_prompt(_node(), task, _route(), {})

    assert "Implement the parser." in prompt
    assert "Write the patch." in prompt
    assert "- src/parser.py" in prompt
    assert "- docs/parser.md" in prompt


def test_prompt_lists_allowed_targets_including_end() -> None:
    task = Task(id="1", description="d")
    prompt = build_node_prompt(_node(), task, _route(), {})

    assert '"review"' in prompt
    assert '"END"' in prompt


def test_prompt_states_problem_is_required_on_a_back_edge() -> None:
    task = Task(id="1", description="d")
    prompt = build_node_prompt(_node(), task, _route(), {})

    assert "`problem` is required" in prompt


def test_prompt_carries_predecessor_summary_and_problem() -> None:
    task = Task(id="1", description="d")
    previous = {
        "draft": {"summary": "drafted the patch", "problem": "tests still fail"}
    }
    prompt = build_node_prompt(_node(), task, _route(), previous)

    assert "drafted the patch" in prompt
    assert "PROBLEM: tests still fail" in prompt
    assert "[draft]" in prompt


def test_prompt_marks_the_first_node() -> None:
    task = Task(id="1", description="d")
    prompt = build_node_prompt(_node(), task, _route(), {})
    assert "first node of the run" in prompt


# ----- the Builder's own authoring contract -----


def test_builder_prompt_names_the_real_workflow_api() -> None:
    for fragment in (
        "Workflow(",
        "workflow.node(",
        "workflow.route(",
        "workflow.entry(",
        "workflow.build()",
        "build_workflow(plan)",
    ):
        assert fragment in BUILDER_SYSTEM_PROMPT, fragment


def test_builder_prompt_names_the_node_result_fields() -> None:
    for field in ("`summary`", "`next_node`", "`reason`", "`problem`"):
        assert field in BUILDER_SYSTEM_PROMPT, field


def test_builder_prompt_names_node_budget_and_its_fields() -> None:
    assert "NodeBudget" in BUILDER_SYSTEM_PROMPT
    for field in ("max_steps", "max_input_tokens", "max_output_tokens"):
        assert field in BUILDER_SYSTEM_PROMPT, field


def test_builder_prompt_lists_the_allowed_imports() -> None:
    assert (
        "workflow, contracts, typing, dataclasses, collections, itertools, json"
        in BUILDER_SYSTEM_PROMPT
    )


def test_builder_prompt_names_the_builder_tools() -> None:
    for tool in (
        'check_graph("dry_run")',
        "accept_graph",
        "report_build_failure",
        "read_plan",
        "summarize_manifest",
    ):
        assert tool in BUILDER_SYSTEM_PROMPT, tool


def test_builder_prompt_forbids_write_file_for_the_graph() -> None:
    assert "do not use the built-in `write_file`" in BUILDER_SYSTEM_PROMPT
