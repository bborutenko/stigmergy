"""Workflow authoring library: rejections, compilation and validation."""

from __future__ import annotations

import hashlib

import pytest

from contracts import (
    Diagnostic,
    GraphManifest,
    NodeBudget,
    NodeManifest,
    NodeResult,
    Plan,
    RouteManifest,
    Task,
)
from workflow import END, ErrorCode, NodeRef, Workflow, WorkflowError, validate_manifest


def _budget() -> NodeBudget:
    return NodeBudget(max_steps=1, max_input_tokens=1, max_output_tokens=1)


def _make_workflow(plan: Plan) -> Workflow:
    return Workflow(plan)


def _add_node(
    workflow: Workflow, node_id: str, task_id: str, **kwargs: object
) -> NodeRef:
    return workflow.node(
        node_id,
        task_id=task_id,
        instructions="do the task",
        budget=_budget(),
        **kwargs,
    )


def _assert_code(excinfo: pytest.ExceptionInfo[WorkflowError], code: ErrorCode) -> None:
    assert excinfo.value.code == code
    assert excinfo.value.to_diagnostic().code == code.value


# --- node() rejections ----------------------------------------------------


def test_node_rejects_duplicate_id(sample_plan: Plan) -> None:
    workflow = _make_workflow(sample_plan)
    _add_node(workflow, "a", "1")
    with pytest.raises(WorkflowError) as excinfo:
        _add_node(workflow, "a", "2")
    _assert_code(excinfo, ErrorCode.E_NODE_DUPLICATE)


def test_node_rejects_end_as_id(sample_plan: Plan) -> None:
    workflow = _make_workflow(sample_plan)
    with pytest.raises(WorkflowError) as excinfo:
        _add_node(workflow, END, "1")
    _assert_code(excinfo, ErrorCode.E_SCHEMA_INVALID)


def test_node_rejects_unknown_task_id(sample_plan: Plan) -> None:
    workflow = _make_workflow(sample_plan)
    with pytest.raises(WorkflowError) as excinfo:
        _add_node(workflow, "a", "ghost")
    _assert_code(excinfo, ErrorCode.E_TASK_UNKNOWN)


def test_node_rejects_skill_outside_envelope(sample_plan: Plan) -> None:
    workflow = _make_workflow(sample_plan)
    with pytest.raises(WorkflowError) as excinfo:
        _add_node(workflow, "a", "1", skills=("ask_human",))
    _assert_code(excinfo, ErrorCode.E_SKILL_DENIED)


def test_node_rejects_non_noderesult_schema(sample_plan: Plan) -> None:
    workflow = _make_workflow(sample_plan)
    with pytest.raises(WorkflowError) as excinfo:
        _add_node(workflow, "a", "1", output_schema=Plan)
    _assert_code(excinfo, ErrorCode.E_SCHEMA_INVALID)


# --- route() / entry() rejections ----------------------------------------


def _two_nodes(plan: Plan) -> tuple[Workflow, NodeRef, NodeRef]:
    workflow = _make_workflow(plan)
    return workflow, _add_node(workflow, "a", "1"), _add_node(workflow, "b", "2")


def test_route_rejects_duplicate_route(sample_plan: Plan) -> None:
    workflow, first, _ = _two_nodes(sample_plan)
    workflow.route(first, [END])
    with pytest.raises(WorkflowError) as excinfo:
        workflow.route(first, [END])
    _assert_code(excinfo, ErrorCode.E_ROUTE_DUPLICATE)


def test_route_rejects_undeclared_source(sample_plan: Plan) -> None:
    workflow, _, _ = _two_nodes(sample_plan)
    with pytest.raises(WorkflowError) as excinfo:
        workflow.route(NodeRef("ghost"), [END])
    _assert_code(excinfo, ErrorCode.E_ROUTE_UNKNOWN)


def test_route_rejects_empty_targets(sample_plan: Plan) -> None:
    workflow, first, _ = _two_nodes(sample_plan)
    with pytest.raises(WorkflowError) as excinfo:
        workflow.route(first, [])
    _assert_code(excinfo, ErrorCode.E_SCHEMA_INVALID)


def test_route_rejects_bare_string_target(sample_plan: Plan) -> None:
    workflow, first, second = _two_nodes(sample_plan)
    with pytest.raises(WorkflowError) as excinfo:
        workflow.route(first, ["b"])
    _assert_code(excinfo, ErrorCode.E_ROUTE_UNKNOWN)
    assert "NodeRef" in excinfo.value.message


def test_entry_rejects_undeclared_node(sample_plan: Plan) -> None:
    workflow, _, _ = _two_nodes(sample_plan)
    with pytest.raises(WorkflowError) as excinfo:
        workflow.entry(NodeRef("ghost"))
    _assert_code(excinfo, ErrorCode.E_ENTRYPOINT)


# --- build() rejections ---------------------------------------------------


def test_build_rejects_missing_entry(sample_plan: Plan) -> None:
    workflow, first, _ = _two_nodes(sample_plan)
    workflow.route(first, [END])
    with pytest.raises(WorkflowError) as excinfo:
        workflow.build()
    _assert_code(excinfo, ErrorCode.E_NO_ENTRY)


def test_build_rejects_node_without_route(make_plan) -> None:
    plan = make_plan(2)
    workflow, first, _ = _two_nodes(plan)
    workflow.entry(first)
    with pytest.raises(WorkflowError) as excinfo:
        workflow.build()
    _assert_code(excinfo, ErrorCode.E_ROUTE_MISSING)


def test_build_rejects_unreachable_node(make_plan) -> None:
    plan = make_plan(2)
    workflow, first, second = _two_nodes(plan)
    workflow.entry(first)
    workflow.route(first, [END])
    workflow.route(second, [END])
    with pytest.raises(WorkflowError) as excinfo:
        workflow.build()
    _assert_code(excinfo, ErrorCode.E_UNREACHABLE)


def test_build_rejects_uncovered_plan_task(make_plan) -> None:
    plan = make_plan(2)
    workflow = _make_workflow(plan)
    only = _add_node(workflow, "a", "1")
    workflow.entry(only)
    workflow.route(only, [END])
    with pytest.raises(WorkflowError) as excinfo:
        workflow.build()
    _assert_code(excinfo, ErrorCode.E_TASK_UNCOVERED)


# --- build() success ------------------------------------------------------


def test_build_sums_node_budgets(sample_plan: Plan) -> None:
    workflow = _make_workflow(sample_plan)
    first = workflow.node(
        "a",
        task_id="1",
        instructions="first",
        budget=NodeBudget(max_steps=2, max_input_tokens=100, max_output_tokens=10),
    )
    second = workflow.node(
        "b",
        task_id="2",
        instructions="second",
        budget=NodeBudget(max_steps=3, max_input_tokens=200, max_output_tokens=20),
    )
    workflow.entry(first)
    workflow.route(first, [second])
    workflow.route(second, [END])
    manifest = workflow.build()

    assert manifest.budget.max_steps == 5
    assert manifest.budget.max_input_tokens == 300
    assert manifest.budget.max_output_tokens == 30


def test_build_plan_hash_matches_and_is_stable(sample_plan: Plan) -> None:
    expected = hashlib.sha256(sample_plan.model_dump_json().encode("utf-8")).hexdigest()

    def compile_one(plan: Plan) -> GraphManifest:
        workflow = _make_workflow(plan)
        first = _add_node(workflow, "a", "1")
        second = _add_node(workflow, "b", "2")
        workflow.entry(first)
        workflow.route(first, [second])
        workflow.route(second, [END])
        return workflow.build()

    first_manifest = compile_one(sample_plan)
    equal_plan = Plan.model_validate_json(sample_plan.model_dump_json())
    second_manifest = compile_one(equal_plan)

    assert first_manifest.plan_sha256 == expected
    assert second_manifest.plan_sha256 == expected
    assert GraphManifest.model_validate(first_manifest.model_dump()) == first_manifest


# --- validate_manifest ----------------------------------------------------


def test_validate_manifest_reports_all_defects_without_raising(make_plan) -> None:
    plan = make_plan(2)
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
                output_schema=NodeResult.model_json_schema(),
                budget=_budget(),
            )
        ],
        routes=[
            RouteManifest(
                src="a", targets=["ghost"], max_iterations=1, on_exhausted=END
            )
        ],
        budget=_budget(),
    )

    diagnostics = validate_manifest(manifest, plan)

    assert all(isinstance(item, Diagnostic) for item in diagnostics)
    codes = {item.code for item in diagnostics}
    assert ErrorCode.E_TASK_UNCOVERED.value in codes
    assert ErrorCode.E_ROUTE_UNKNOWN.value in codes


def test_validate_manifest_zero_iterations_fails_at_construction() -> None:
    with pytest.raises(Exception):
        RouteManifest(src="a", targets=["END"], max_iterations=0, on_exhausted="END")
