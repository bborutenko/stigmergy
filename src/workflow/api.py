"""The authoring library that model-written ``graph.py`` imports.

A generated file receives the ``Plan`` and returns a ``Workflow``: it declares
nodes, wires one route out of each node, names an entry point, and calls
``build()``. Nothing here imports a framework, reads settings or needs an API
key — the generated file is executed in a bare ``-I`` interpreter.

``NodeRef`` is an opaque handle. An edge endpoint is a ``NodeRef`` (or the
constant ``END``), never a bare string, so a mistyped endpoint is a validation
error instead of a node that silently never runs.

The three-node with-retry workflow below is the shape most generated files take::

    from contracts import NodeBudget, Plan
    from workflow import END, Workflow

    def build_workflow(plan: Plan) -> Workflow:
        workflow = Workflow(plan)
        first, second, third = plan.sequence  # task ids come from the plan

        draft = workflow.node(
            "draft",
            task_id=first,
            instructions="Write the patch described by the task.",
            skills=("read_file", "write_file", "edit_file"),
            budget=NodeBudget(max_steps=20, max_input_tokens=80_000, max_output_tokens=8_000),
        )
        check = workflow.node(
            "check",
            task_id=second,
            instructions="Run the project's checks and report what failed.",
            skills=("read_file", "grep"),
            budget=NodeBudget(max_steps=10, max_input_tokens=40_000, max_output_tokens=4_000),
        )
        summarise = workflow.node(
            "summarise",
            task_id=third,
            instructions="Summarise the final state for the judger.",
            skills=("read_file",),
            budget=NodeBudget(max_steps=5, max_input_tokens=20_000, max_output_tokens=2_000),
        )

        workflow.entry(draft)
        workflow.route(draft, [check])
        # check may send the work back to draft at most twice; summarise is the
        # ordinary forward exit, and once the retry cap is spent the run ends.
        workflow.route(check, [draft, summarise], max_iterations=2, on_exhausted=END)
        workflow.route(summarise, [END])
        return workflow

``max_iterations`` counts how many times a *back-edge* — a transition to a node
that can reach the route's source again — may be selected. Once the cap is used
up the run continues at ``on_exhausted``. Because every route carries a cap and a
fallback, no manifest can loop forever.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from pydantic import BaseModel

from contracts import (
    GENERAL_ENVELOPE,
    GraphManifest,
    NodeBudget,
    NodeManifest,
    NodeResult,
    Plan,
    RouteManifest,
)

from .errors import ErrorCode, WorkflowError
from .validate import structural_errors

END: Final[str] = "END"
"""Terminal marker for a route. A plain string, so manifests stay JSON-serialisable."""

SCHEMA_VERSION: Final[int] = 1
COMPILER_VERSION: Final[str] = "1"


@dataclass(frozen=True)
class NodeRef:
    """Opaque handle to a declared node, so an edge endpoint cannot be a typo."""

    id: str


class Workflow:
    """Accumulates nodes and routes for one plan, then compiles a manifest."""

    def __init__(self, plan: Plan) -> None:
        self._plan = plan
        self._task_ids = {task.id for task in plan.tasks}
        self._nodes: dict[str, NodeManifest] = {}
        self._routes: dict[str, RouteManifest] = {}
        self._entry: str | None = None

    def node(
        self,
        node_id: str,
        *,
        task_id: str,
        instructions: str,
        skills: Sequence[str] = (),
        output_schema: type[BaseModel] = NodeResult,
        budget: NodeBudget,
    ) -> NodeRef:
        """Declare one node and return its handle.

        Rejects, eagerly and with its own code: a duplicate or reserved id, a task
        id the plan does not contain, a skill outside the General envelope, a
        schema that is not a ``NodeResult`` subclass, and empty instructions.
        """
        if not node_id.strip():
            raise WorkflowError(
                ErrorCode.E_SCHEMA_INVALID, "a node id may not be empty"
            )
        if node_id == END:
            raise WorkflowError(
                ErrorCode.E_SCHEMA_INVALID,
                f"node id {END!r} is reserved for the terminal marker; pick another id",
                node_id=node_id,
            )
        if node_id in self._nodes:
            raise WorkflowError(
                ErrorCode.E_NODE_DUPLICATE,
                f"node id {node_id!r} is declared more than once",
                node_id=node_id,
            )
        if task_id not in self._task_ids:
            raise WorkflowError(
                ErrorCode.E_TASK_UNKNOWN,
                f"node {node_id!r} claims task {task_id!r}, which is not in the plan; "
                f"legal task ids: {_legal(self._task_ids)}",
                node_id=node_id,
                task_id=task_id,
            )
        denied = sorted({skill for skill in skills if skill not in GENERAL_ENVELOPE})
        if denied:
            raise WorkflowError(
                ErrorCode.E_SKILL_DENIED,
                f"node {node_id!r} requests the skill(s) {denied} outside the General "
                f"envelope; legal skills: {_legal(set(GENERAL_ENVELOPE))}",
                node_id=node_id,
            )
        if not (isinstance(output_schema, type) and issubclass(output_schema, NodeResult)):
            raise WorkflowError(
                ErrorCode.E_SCHEMA_INVALID,
                f"node {node_id!r} output_schema must be a NodeResult subclass, "
                f"got {output_schema!r}",
                node_id=node_id,
            )
        if not instructions.strip():
            raise WorkflowError(
                ErrorCode.E_SCHEMA_INVALID,
                f"node {node_id!r} has empty instructions",
                node_id=node_id,
            )

        self._nodes[node_id] = NodeManifest(
            id=node_id,
            task_id=task_id,
            skills=list(skills),
            instructions=instructions,
            output_schema=output_schema.model_json_schema(),
            budget=budget,
        )
        return NodeRef(node_id)

    def route(
        self,
        src: NodeRef,
        targets: Sequence[NodeRef | str],
        *,
        max_iterations: int = 1,
        on_exhausted: NodeRef | str = END,
    ) -> None:
        """Declare the single route leaving ``src``.

        ``targets`` are the ids the node may return as ``next_node``: ``NodeRef``
        handles for declared nodes, or ``END``. Strings other than ``END`` are
        rejected — a node is named by its handle.

        ``max_iterations`` is how many times a back-edge (a transition to a node
        that can reach ``src`` again) may be selected; once it is used up the run
        continues at ``on_exhausted``. Every route therefore carries both a cap and
        a fallback, so no manifest can loop forever.
        """
        if src.id not in self._nodes:
            raise WorkflowError(
                ErrorCode.E_ROUTE_UNKNOWN,
                f"route source {src.id!r} is not a declared node; declare it with "
                f"node() first",
                node_id=src.id,
            )
        if src.id in self._routes:
            raise WorkflowError(
                ErrorCode.E_ROUTE_DUPLICATE,
                f"node {src.id!r} already declares a route; each node has exactly one",
                node_id=src.id,
            )
        if max_iterations < 1:
            raise WorkflowError(
                ErrorCode.E_SCHEMA_INVALID,
                f"route from {src.id!r} has max_iterations={max_iterations}; it must be "
                f"at least 1",
                node_id=src.id,
            )
        if not targets:
            raise WorkflowError(
                ErrorCode.E_SCHEMA_INVALID,
                f"route from {src.id!r} declares no targets; include {END!r} if the "
                f"node may finish",
                node_id=src.id,
            )

        resolved = [self._target(target, src=src.id, what="target") for target in targets]
        duplicates = sorted({target for target in resolved if resolved.count(target) > 1})
        if duplicates:
            raise WorkflowError(
                ErrorCode.E_ROUTE_DUPLICATE,
                f"route from {src.id!r} lists the target(s) {duplicates} more than once",
                node_id=src.id,
            )
        fallback = self._target(on_exhausted, src=src.id, what="on_exhausted")

        self._routes[src.id] = RouteManifest(
            src=src.id,
            targets=resolved,
            max_iterations=max_iterations,
            on_exhausted=fallback,
        )

    def entry(self, node: NodeRef) -> None:
        """Name the node a run starts at. May be called once per workflow."""
        if node.id not in self._nodes:
            raise WorkflowError(
                ErrorCode.E_ENTRYPOINT,
                f"entry node {node.id!r} is not a declared node; declare it with node() "
                f"first",
                node_id=node.id,
            )
        self._entry = node.id

    def build(self) -> GraphManifest:
        """Compile the manifest, then run the full structural validation.

        Raises the first ``WorkflowError`` found, so the generated file fails with
        one actionable message instead of a partial manifest.
        """
        if self._entry is None:
            raise WorkflowError(
                ErrorCode.E_NO_ENTRY,
                "the workflow declares no entry node; call entry() before build()",
            )

        manifest = GraphManifest(
            schema_version=SCHEMA_VERSION,
            compiler_version=COMPILER_VERSION,
            plan_sha256=hashlib.sha256(
                self._plan.model_dump_json().encode("utf-8")
            ).hexdigest(),
            entry=self._entry,
            nodes=list(self._nodes.values()),
            routes=list(self._routes.values()),
            budget=_sum_budgets(list(self._nodes.values())),
        )
        for error in structural_errors(manifest, self._plan):
            raise error
        return manifest

    def _target(self, target: NodeRef | str, *, src: str, what: str) -> str:
        """Resolve one route endpoint to a node id or ``END``."""
        if isinstance(target, NodeRef):
            if target.id in self._nodes:
                return target.id
            raise WorkflowError(
                ErrorCode.E_ROUTE_UNKNOWN,
                f"route from {src!r} {what} {target.id!r} is not a declared node; "
                f"legal ids: {_legal(set(self._nodes))}",
                node_id=src,
            )
        if target == END:
            return END
        raise WorkflowError(
            ErrorCode.E_ROUTE_UNKNOWN,
            f"route from {src!r} {what} {target!r} is not allowed: pass a NodeRef for "
            f"a node, or the constant END",
            node_id=src,
        )


def _sum_budgets(nodes: list[NodeManifest]) -> NodeBudget:
    return NodeBudget(
        max_steps=sum(node.budget.max_steps for node in nodes),
        max_input_tokens=sum(node.budget.max_input_tokens for node in nodes),
        max_output_tokens=sum(node.budget.max_output_tokens for node in nodes),
    )


def _legal(ids: set[str]) -> str:
    return ", ".join(sorted(ids)) if ids else "(none)"
