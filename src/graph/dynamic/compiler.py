"""Turn a validated ``GraphManifest`` into a runnable LangGraph.

The compiler is the only place that knows LangGraph exists. It trusts the
manifest: structure was already validated before it gets here (the ``structure``
rung), so it does not re-check reachability, task coverage or route shape. What
it does enforce at run time is the one rule that depends on what an agent
chooses: a node's ``next_node`` must be a target of that node's route, and a
back-edge target may be chosen only ``max_iterations`` times before the route
falls back to ``on_exhausted``.

Back edges are the edges of a depth-first walk from the entry that point at a
node still on the walk's stack — exactly the edges that close a cycle. A forward
edge into a retry loop is a tree edge, so it never consumes the retry allowance
belonging to the edge that sends the work back.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from langgraph.graph import END as LANGGRAPH_END
from langgraph.graph import StateGraph
from langgraph.graph.state import CompiledStateGraph

from contracts import (
    GraphManifest,
    NodeManifest,
    Plan,
    RouteManifest,
    Task,
    as_dict,
)
from events import EventSink, event, emit
from workflow import END

from .nodes import NodeCallable, NodeFactory
from .prompts import build_node_prompt
from .state import GraphState, pair_key


class RoutingError(Exception):
    """A node selected a ``next_node`` its route does not allow."""

    def __init__(self, node_id: str, target: str, allowed: list[str]) -> None:
        self.node_id = node_id
        self.target = target
        self.allowed = allowed
        super().__init__(
            f"node {node_id!r} selected next_node {target!r}, which is not in its "
            f"route; allowed targets: {', '.join(allowed) or '(none)'}"
        )


def compile_manifest(
    manifest: GraphManifest,
    plan: Plan,
    factory: NodeFactory,
    *,
    recursion_limit: int,
    on_event: EventSink = emit,
) -> CompiledStateGraph:
    """Compile ``manifest`` into a LangGraph bound to ``recursion_limit`` steps.

    LangGraph in this environment applies no default recursion limit, so the
    limit is part of the compiled graph rather than the caller's invoke config.

    ``on_event`` receives each node's started/finished/failed event. It defaults
    to the ambient stream writer; a caller that runs this graph as a nested graph
    passes the sink captured in its own run instead, because the nested writer
    does not reach the parent stream.
    """
    tasks = {task.id: task for task in plan.tasks}
    routes = {route.src: route for route in manifest.routes}
    back_targets = _back_targets(manifest)

    graph: StateGraph = StateGraph(GraphState)
    for node in manifest.nodes:
        route = routes.get(node.id)
        if route is None:
            raise ValueError(f"node {node.id!r} has no route; the manifest is not valid")
        task = tasks.get(node.task_id)
        if task is None:
            raise ValueError(
                f"node {node.id!r} claims task {node.task_id!r}, which the plan does "
                f"not contain"
            )
        graph.add_node(
            node.id,
            NodeStep(
                node=node,
                task=task,
                route=route,
                invoke=factory(node),
                back_targets=back_targets[node.id],
                on_event=on_event,
            ),
        )
        graph.add_conditional_edges(node.id, route_pending, _target_map(route))

    graph.set_entry_point(manifest.entry)
    return graph.compile().with_config({"recursion_limit": recursion_limit})


def initial_state() -> GraphState:
    """The empty state a dry run starts from."""
    return {"node_outputs": {}, "route_counts": {}, "pending_next": "", "trace": []}


class NodeStep:
    """The callable LangGraph runs for one manifest node.

    It builds the node prompt from the handoff so far, invokes the node agent,
    validates the agent's ``next_node`` against the route, and returns the state
    delta LangGraph folds into the run.
    """

    def __init__(
        self,
        *,
        node: NodeManifest,
        task: Task,
        route: RouteManifest,
        invoke: NodeCallable,
        back_targets: frozenset[str],
        on_event: EventSink = emit,
    ) -> None:
        """Bind one manifest node to the callable that executes it.

        ``node`` is the manifest node this step stands for; its id names the
        result and the trace entry. ``task`` is the plan task the node covers,
        rendered into the prompt. ``route`` is the node's outgoing route, whose
        targets bound the legal ``next_node`` and whose ``max_iterations`` and
        ``on_exhausted`` bound the back-edge allowance. ``invoke`` is the agent
        callable built by the factory. ``back_targets`` is the subset of the
        route's targets that close a cycle, and so consume the retry allowance.
        ``on_event`` receives this step's started/finished/failed progress event;
        its default writes to the ambient stream, the same node emitting its own
        events when the graph streams.
        """
        self.node = node
        self.task = task
        self.route = route
        self.invoke = invoke
        self.back_targets = back_targets
        self.on_event = on_event
        self.allowed = list(route.targets)

    def __call__(self, state: GraphState) -> dict[str, Any]:
        node_id = self.node.id
        task_id = self.task.id
        self.on_event(event("node", node_id, "started", detail=task_id))
        try:
            delta = self._step(state)
        except Exception:
            self.on_event(event("node", node_id, "failed", detail=task_id))
            raise
        self.on_event(event("node", node_id, "finished", detail=task_id))
        return delta

    def _step(self, state: GraphState) -> dict[str, Any]:
        node = self.node
        prompt = build_node_prompt(
            node, self.task, self.route, state.get("node_outputs", {})
        )
        result = as_dict(self.invoke(prompt))

        next_node = result.get("next_node")
        if not isinstance(next_node, str) or not next_node:
            raise RoutingError(
                node.id,
                "<missing>" if next_node is None else str(next_node),
                self.allowed,
            )
        if next_node not in self.allowed:
            raise RoutingError(node.id, next_node, self.allowed)

        effective = next_node
        delta: dict[str, int] = {}
        if next_node != END and next_node in self.back_targets:
            key = pair_key(node.id, next_node)
            if state.get("route_counts", {}).get(key, 0) >= self.route.max_iterations:
                # The retry allowance is spent: take the declared fallback and
                # do not count the transition against the cap.
                effective = self.route.on_exhausted
            else:
                delta[key] = 1

        return {
            "node_outputs": {node.id: result},
            "route_counts": delta,
            "pending_next": effective,
            "trace": [node.id],
        }


def route_pending(state: GraphState) -> str:
    """Conditional-edge router: follow the target the last node selected."""
    return state["pending_next"]


def _target_map(route: RouteManifest) -> dict[str, str]:
    """Map every value the router may return onto a LangGraph node name."""
    mapping: dict[str, str] = {}
    for target in route.targets:
        mapping[target] = _endpoint(target)
    mapping[route.on_exhausted] = _endpoint(route.on_exhausted)
    return mapping


def _endpoint(target: str) -> str:
    return LANGGRAPH_END if target == END else target


def _successors(route: RouteManifest, routes: dict[str, RouteManifest]) -> list[str]:
    """The node ids the DFS walk follows out of ``route``.

    Only targets that name a declared node are followed; ``on_exhausted`` is
    included when it declares a node the route's targets do not already cover,
    because it is a transition too.
    """
    out = [target for target in route.targets if target in routes]
    if route.on_exhausted in routes and route.on_exhausted not in out:
        out.append(route.on_exhausted)
    return out


def _back_targets(manifest: GraphManifest) -> dict[str, frozenset[str]]:
    """Classify ``src -> target`` edges of a DFS from the entry as back edges.

    A target is a back target for ``src`` when the walk reaches it while ``src``
    is still on the stack — choosing it closes a cycle. ``on_exhausted`` is
    followed during the walk (it is a transition too) but is never a back target:
    it is not a value an agent chooses.
    """
    routes = {route.src: route for route in manifest.routes}
    order = [manifest.entry, *(node.id for node in manifest.nodes)]
    white, gray, black = 0, 1, 2
    color = {node_id: white for node_id in routes}
    back: dict[str, set[str]] = {node_id: set() for node_id in routes}

    for start in order:
        if start not in routes or color[start] != white:
            continue
        color[start] = gray
        stack: list[tuple[str, Iterator[str]]] = [
            (start, iter(_successors(routes[start], routes)))
        ]
        while stack:
            node_id, successors = stack[-1]
            descended = False
            for target in successors:
                if color[target] == gray:
                    if target in routes[node_id].targets:
                        back[node_id].add(target)
                elif color[target] == white:
                    color[target] = gray
                    stack.append((target, iter(_successors(routes[target], routes))))
                    descended = True
                    break
            if not descended:
                color[node_id] = black
                stack.pop()

    return {node_id: frozenset(targets) for node_id, targets in back.items()}
