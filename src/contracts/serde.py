"""Normalisation helpers for structured results.

A structured result reaches the system as either a pydantic model (the planner's
``Plan``, an agent's typed answer) or a plain mapping (a scripted fake, a decoded
JSON payload). :func:`as_dict` flattens both to one JSON-shaped ``dict`` so no
consumer has to branch on the concrete type.

The module is stdlib plus pydantic only: it belongs to the wire-format contract
and must stay importable without any framework.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel


def as_dict(value: Any) -> dict[str, Any]:
    """Normalise a structured result (pydantic model or mapping) to a plain dict."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, Mapping):
        return dict(value)
    raise TypeError(
        f"expected a pydantic model or a mapping, got {type(value).__name__}"
    )
