"""How a compiled node gets its agent, and how tests get a scripted one.

``NodeFactory`` is the seam between the compiler and the model: the compiler
never builds an agent itself, it asks the factory for a callable that takes the
prompt and returns the node's structured result as a plain ``dict``. That keeps
the real model out of the dry run and lets a fake substitute deterministic
results.

``GeneralNodeFactory`` is the production side. It imports ``general.agents``
lazily, so importing this package does not require an API key or a ``.env``.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Callable
from typing import Any, Protocol

from contracts import NodeManifest, as_dict
from workspace import extract_changes

ChangesSink = Callable[[list[dict[str, Any]]], None]

NodeCallable = Callable[[str], dict[str, Any]]
"""Takes the rendered node prompt, returns the node's structured result."""

_ROUTING_POLICY = """\
ROUTING
Your final result's `next_node` must be one of the ids this prompt offers you, or
"END" to stop the run. If `next_node` names a node that already ran, `problem` is
required and must state the concrete defect that node has to fix; leave it null
when you move to a node that has not run yet or finish with "END".
"""


class NodeFactory(Protocol):
    """Builds the callable that executes one manifest node."""

    def __call__(self, node: NodeManifest) -> NodeCallable: ...


class GeneralNodeFactory:
    """Production factory: one General agent instance per manifest node.

    ``_changes_sink`` is optional: when set, each node invocation forwards the
    workspace change records it produced to the sink, including the partial
    log when the invocation raises.
    """

    def __init__(self, *, _changes_sink: ChangesSink | None = None) -> None:
        self._changes_sink = _changes_sink

    def with_changes_sink(self, sink: ChangesSink) -> GeneralNodeFactory:
        """A copy of this factory that reports each node's changes to ``sink``."""
        return GeneralNodeFactory(_changes_sink=sink)

    def __call__(self, node: NodeManifest) -> NodeCallable:
        # Imported here, not at module scope: `general.agents` reads settings,
        # which needs an API key. The compiler must be importable without one.
        from general.agents import build_general_agent

        agent = build_general_agent(
            instructions=node.instructions.strip() + "\n\n" + _ROUTING_POLICY,
            output_schema=node.output_schema,
        )

        def invoke(prompt: str) -> dict[str, Any]:
            thread_id = str(uuid.uuid4())
            config = {"configurable": {"thread_id": thread_id}}
            try:
                result = agent.invoke(
                    {"messages": [{"role": "user", "content": prompt}]},
                    config=config,
                )
            except BaseException:
                if self._changes_sink is not None:
                    self._changes_sink(extract_changes(agent, config))
                raise
            if self._changes_sink is not None:
                self._changes_sink(extract_changes(agent, config, result))
            # The agent is built with `response_format`, so the typed answer is
            # under this key. A missing key is a broken agent, not a missing
            # result: let it raise instead of inventing a default.
            return as_dict(result["structured_response"])

        return invoke


class FakeNodeFactory:
    """Deterministic factory: replays scripted results, records every call.

    ``scripts`` maps a node id to the results it returns, in order. Once a node's
    script is exhausted its last entry repeats, so a retry loop can be exercised
    without knowing how many times it runs.
    """

    def __init__(self, scripts: dict[str, list[dict[str, Any]]]) -> None:
        self._scripts = {node_id: list(results) for node_id, results in scripts.items()}
        self._cursor: dict[str, int] = defaultdict(int)
        self.calls: list[tuple[str, str]] = []

    def __call__(self, node: NodeManifest) -> NodeCallable:
        def invoke(prompt: str) -> dict[str, Any]:
            self.calls.append((node.id, prompt))
            script = self._scripts.get(node.id)
            if not script:
                raise KeyError(f"FakeNodeFactory has no scripted result for node {node.id!r}")
            index = self._cursor[node.id]
            self._cursor[node.id] = index + 1
            return dict(script[min(index, len(script) - 1)])

        return invoke
