"""The Builder's own authoring contract."""

from __future__ import annotations

from builder import BUILDER_SYSTEM_PROMPT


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
