"""Small helpers shared across the static graph modules."""

from __future__ import annotations

from typing import Any

from contracts import as_dict

_DETAIL_LIMIT = 200


def _short(text: str) -> str:
    """Collapse whitespace and cap a detail so one event stays one line."""
    collapsed = " ".join(str(text).split())
    if len(collapsed) <= _DETAIL_LIMIT:
        return collapsed
    return collapsed[: _DETAIL_LIMIT - 1] + "…"


def _structured(result: dict[str, Any], agent: str) -> dict[str, Any]:
    """The typed payload an agent returned, or an error naming the agent.

    An agent that ends without producing its response model leaves nothing to
    read; saying so beats a bare ``KeyError`` in the run's error line.
    """
    payload = result.get("structured_response")
    if payload is None:
        raise RuntimeError(f"the {agent} returned no structured response")
    return as_dict(payload)
