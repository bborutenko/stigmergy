"""The state one compiled dynamic-graph run carries.

``GraphState`` is the only state shared by every node of a compiled manifest.
Each node returns a *partial* update: its own structured result, the route
counters it incremented, the next node it selected, and its own id appended to
the trace. The reducers below fold those partial updates into the running state,
so a node never has to read-modify-write a shared dictionary itself.

This module imports nothing but ``typing``: the state shape is plain data.
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


def merge_outputs(
    left: dict[str, dict[str, Any]],
    right: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Fold two ``node_id -> result`` maps, the newer entry winning per id."""
    if not left:
        return dict(right)
    if not right:
        return dict(left)
    merged = dict(left)
    merged.update(right)
    return merged


def sum_counts(
    left: dict[str, int],
    right: dict[str, int],
) -> dict[str, int]:
    """Fold two ``pair key -> count`` maps by adding the deltas per key."""
    if not left:
        return dict(right)
    if not right:
        return dict(left)
    merged = dict(left)
    for key, delta in right.items():
        merged[key] = merged.get(key, 0) + delta
    return merged


class GraphState(TypedDict):
    """The running state of one compiled manifest.

    - ``node_outputs`` — structured result per node id that has run, so a node's
      prompt can carry the predecessor handoff.
    - ``route_counts`` — how many times each ``src->target`` back-edge pair has
      been chosen; keyed by :func:`pair_key`.
    - ``pending_next`` — the target the last node selected, replaced on every
      node (no reducer), which the router reads.
    - ``trace`` — visited node ids in order, appended to.
    """

    node_outputs: Annotated[dict[str, dict[str, Any]], merge_outputs]
    route_counts: Annotated[dict[str, int], sum_counts]
    pending_next: str
    trace: Annotated[list[str], operator.add]


def pair_key(src: str, target: str) -> str:
    """Key a ``src -> target`` transition in ``route_counts``."""
    return f"{src}->{target}"
