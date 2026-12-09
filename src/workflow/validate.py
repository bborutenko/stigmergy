"""Structural checks over a compiled ``GraphManifest``.

``Workflow.build`` raises the first error this module finds; ``validate_manifest``
collects them all and returns diagnostics, for a manifest loaded from disk (or a
hand-edited one). Both paths run the same generator, so the two can never
disagree about what "valid" means.

Checks, in the order they are reported:

1. every node id is unique and none is the reserved ``"END"``;
2. no route is declared twice for the same source, and no route leaves an
   undeclared node;
3. ``entry`` names a declared node;
4. every node declares exactly one route;
5. every route target and ``on_exhausted`` is a declared node id or ``"END"``;
6. every node is reachable from ``entry`` following route targets;
7. from every node, ``"END"`` is reachable following targets plus ``on_exhausted``;
8. every plan task is executed by at least one node, and no node claims a task
   the plan does not contain;
9. ``on_exhausted`` never re-enters its own cycle, so an exhausted route cannot
   bounce straight back into the loop it just left.

No check depends on run state, so a manifest that passes here is safe to execute.
"""

from __future__ import annotations

from collections.abc import Iterator

from contracts import Diagnostic, GraphManifest, Plan, RouteManifest

from .errors import ErrorCode, WorkflowError


def structural_errors(manifest: GraphManifest, plan: Plan) -> Iterator[WorkflowError]:
    """Yield every structural problem in ``manifest``, in reporting order.

    Imported by ``Workflow.build`` (which raises the first) and used unmodified by
    ``validate_manifest`` (which keeps them all).
    """
    # api.py owns the END constant; importing it at module scope would be circular.
    from .api import END

    node_ids = [node.id for node in manifest.nodes]
    declared = set(node_ids)

    # 1. Node ids are unique and never the reserved terminal marker.
    seen: set[str] = set()
    for node_id in node_ids:
        if node_id == END:
            yield WorkflowError(
                ErrorCode.E_SCHEMA_INVALID,
                f"node id {END!r} is reserved for the terminal marker; pick another id",
                node_id=node_id,
            )
            continue
        if node_id in seen:
            yield WorkflowError(
                ErrorCode.E_NODE_DUPLICATE,
                f"node id {node_id!r} is declared more than once",
                node_id=node_id,
            )
        seen.add(node_id)

    # 2. One route per source, and every source is a declared node.
    routes: dict[str, RouteManifest] = {}
    for route in manifest.routes:
        if route.src in routes:
            yield WorkflowError(
                ErrorCode.E_ROUTE_DUPLICATE,
                f"node {route.src!r} declares more than one route",
                node_id=route.src,
            )
            continue
        routes[route.src] = route
        if route.src not in declared:
            yield WorkflowError(
                ErrorCode.E_ROUTE_UNKNOWN,
                f"route leaves from {route.src!r}, which is not a declared node",
                node_id=route.src,
            )

    # 3. The entry node exists.
    if manifest.entry not in declared:
        yield WorkflowError(
            ErrorCode.E_ENTRYPOINT,
            f"entry {manifest.entry!r} is not a declared node; legal ids: {_ids(declared)}",
        )

    # 4. Every declared node has a route.
    for node_id in node_ids:
        if node_id not in routes:
            yield WorkflowError(
                ErrorCode.E_ROUTE_MISSING,
                f"node {node_id!r} declares no route; every node needs one, even if "
                f"its only target is {END!r}",
                node_id=node_id,
            )

    # 5. Route targets and fallbacks point at declared nodes or END.
    for node_id in node_ids:
        route = routes.get(node_id)
        if route is None:
            continue
        repeated = sorted({target for target in route.targets if route.targets.count(target) > 1})
        if repeated:
            yield WorkflowError(
                ErrorCode.E_ROUTE_DUPLICATE,
                f"route from {node_id!r} lists the target(s) {repeated} more than once",
                node_id=node_id,
            )
        for target in route.targets:
            if target not in declared and target != END:
                yield WorkflowError(
                    ErrorCode.E_ROUTE_UNKNOWN,
                    f"route from {node_id!r} targets {target!r}, which is neither a "
                    f"declared node nor {END!r}; legal ids: {_ids(declared)}",
                    node_id=node_id,
                )
        if route.on_exhausted not in declared and route.on_exhausted != END:
            yield WorkflowError(
                ErrorCode.E_ROUTE_UNKNOWN,
                f"route from {node_id!r} exhausts to {route.on_exhausted!r}, which is "
                f"neither a declared node nor {END!r}; legal ids: {_ids(declared)}",
                node_id=node_id,
            )

    # 6. Everything is reachable from the entry node.
    if manifest.entry in declared:
        reachable = _reachable_nodes(manifest.entry, routes, declared, include_fallback=False)
        for node_id in node_ids:
            if node_id not in reachable:
                yield WorkflowError(
                    ErrorCode.E_UNREACHABLE,
                    f"node {node_id!r} cannot be reached from the entry node {manifest.entry!r}",
                    node_id=node_id,
                )

    # 7. Liveness: some path from every node reaches END, so no path can run
    # forever. This does not require END to be a direct target of every route.
    for node_id in node_ids:
        if node_id not in routes:
            continue  # already reported as E_ROUTE_MISSING; a dead end is noise
        if not _reaches_end(node_id, routes, declared, END):
            yield WorkflowError(
                ErrorCode.E_DEAD_END,
                f"node {node_id!r} has no path to {END!r}: every cycle needs a way out",
                node_id=node_id,
            )

    # 8. Node/task agreement.
    plan_task_ids = {task.id for task in plan.tasks}
    for node in manifest.nodes:
        if node.task_id not in plan_task_ids:
            yield WorkflowError(
                ErrorCode.E_TASK_UNKNOWN,
                f"node {node.id!r} claims task {node.task_id!r}, which is not in the plan; "
                f"legal task ids: {_ids(plan_task_ids)}",
                node_id=node.id,
                task_id=node.task_id,
            )
    covered = {node.task_id for node in manifest.nodes}
    uncovered = sorted(plan_task_ids - covered)
    if uncovered:
        yield WorkflowError(
            ErrorCode.E_TASK_UNCOVERED,
            f"plan task(s) {uncovered} are not executed by any node",
        )

    # 9. An exhausted route must leave the cycle, not re-enter it.
    for node_id in node_ids:
        route = routes.get(node_id)
        if route is None or route.on_exhausted not in declared:
            continue
        if node_id in _reachable_nodes(
            route.on_exhausted, routes, declared, include_fallback=True
        ):
            yield WorkflowError(
                ErrorCode.E_EXHAUSTED_LOOP,
                f"node {node_id!r} exhausts to {route.on_exhausted!r}, from which "
                f"{node_id!r} is reachable again: the fallback re-enters its own cycle",
                node_id=node_id,
            )


def validate_manifest(manifest: GraphManifest, plan: Plan) -> list[Diagnostic]:
    """Return every structural problem in ``manifest``, as diagnostics.

    Never raises for a *structural* problem: an empty list means the manifest is
    safe to execute. A malformed plan or a manifest that pydantic already
    rejected never reaches here.
    """
    return [error.to_diagnostic() for error in structural_errors(manifest, plan)]


def _ids(ids: set[str]) -> str:
    return ", ".join(sorted(ids)) if ids else "(none)"


def _edges(
    node_id: str,
    routes: dict[str, RouteManifest],
    declared: set[str],
    *,
    include_fallback: bool,
) -> list[str]:
    """Node ids reachable from ``node_id`` in one step."""
    route = routes.get(node_id)
    if route is None:
        return []
    targets = [target for target in route.targets if target in declared]
    if include_fallback and route.on_exhausted in declared:
        targets.append(route.on_exhausted)
    return targets


def _reachable_nodes(
    start: str,
    routes: dict[str, RouteManifest],
    declared: set[str],
    *,
    include_fallback: bool,
) -> set[str]:
    """Every node id reachable from ``start`` (``start`` included)."""
    seen = {start}
    stack = [start]
    while stack:
        current = stack.pop()
        for target in _edges(
            current, routes, declared, include_fallback=include_fallback
        ):
            if target not in seen:
                seen.add(target)
                stack.append(target)
    return seen


def _reaches_end(
    start: str,
    routes: dict[str, RouteManifest],
    declared: set[str],
    end: str,
) -> bool:
    """True when some walk from ``start`` can stop at ``end``."""
    seen = {start}
    stack = [start]
    while stack:
        current = stack.pop()
        route = routes.get(current)
        if route is None:
            continue
        if end in route.targets or route.on_exhausted == end:
            return True
        for target in _edges(current, routes, declared, include_fallback=True):
            if target not in seen:
                seen.add(target)
                stack.append(target)
    return False
