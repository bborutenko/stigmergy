"""The prompt a dynamic-graph node hands to its agent.

``build_node_prompt`` is what one compiled-graph node hands to its agent. The
prompt is assembled from data only — the node, its plan task, its route and the
outputs of the nodes that already ran — so it is deterministic, inspectable and
free of framework types. It is the *handoff*: what the node must do, where the
run came from, and exactly which values its ``next_node`` may take.
"""

from __future__ import annotations

from typing import Any

from contracts import NodeManifest, RouteManifest, Task

_END_RULE = (
    'Use "END" when the work is finished and no further node is needed; '
    '"END" is not a node, it stops the run.'
)


def build_node_prompt(
    node: NodeManifest,
    task: Task,
    route: RouteManifest,
    previous_outputs: dict[str, dict[str, Any]],
) -> str:
    """Render the prompt for one node invocation.

    Args:
        node: The manifest node being executed.
        task: The plan task ``node.task_id`` names.
        route: The single route leaving ``node``.
        previous_outputs: Structured results of the nodes that already ran, in
            execution order. Their ``summary`` and ``problem`` are the handoff.
    """
    lines: list[str] = [
        f"NODE {node.id} (plan task {task.id})",
        "",
        "TASK",
        task.description.strip(),
        "",
        "RELEVANT FILES",
        _files(task.relevant_files),
        "",
        "NODE INSTRUCTIONS",
        node.instructions.strip(),
        "",
        "ROUTING",
        f"After this node, the run continues at one of: {_targets(route)}.",
        _END_RULE,
        (
            "If you choose a node that already ran in this run — sending the work "
            "back — `problem` is required and must name the concrete defect that "
            "node must fix. Leave `problem` null when you move to a node that has "
            "not run yet or finish with \"END\"."
        ),
        (
            f"If this route's retry allowance is used up, the run continues at "
            f"\"{route.on_exhausted}\" instead of the node you asked for; the "
            "selection is not retried."
        ),
        "",
        "HANDOFF FROM PREVIOUS NODES",
        _handoff(previous_outputs),
    ]
    return "\n".join(lines).rstrip() + "\n"


def _targets(route: RouteManifest) -> str:
    """The allowed ``next_node`` values, as a quoted list."""
    return ", ".join(f'"{target}"' for target in route.targets)


def _files(paths: list[str]) -> str:
    if not paths:
        return "(this task touches no file)"
    return "\n".join(f"- {path}" for path in paths)


def _handoff(previous_outputs: dict[str, dict[str, Any]]) -> str:
    if not previous_outputs:
        return "(this is the first node of the run; there is no handoff)"

    blocks: list[str] = []
    for node_id, output in previous_outputs.items():
        summary = str(output.get("summary") or "(no summary)").strip()
        problem = output.get("problem")
        block = [f"[{node_id}]", summary]
        if problem:
            block.append(f"PROBLEM: {str(problem).strip()}")
        blocks.append("\n".join(block))
    return "\n\n".join(blocks)
