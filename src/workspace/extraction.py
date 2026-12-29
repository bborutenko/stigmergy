"""Best-effort extraction of recorded changes from an agent invocation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .changes import ChangeRecord


def extract_changes(
    agent: Any,
    config: Mapping[str, Any] | None = None,
    result: Any = None,
) -> list[ChangeRecord]:
    """Collect ``changes`` recorded by an agent invocation.

    A successful result may carry the state under ``changes`` directly. When
    no result is available (an exception path) or it does not expose state,
    the agent's checkpointed state is read for ``config``. Any failure while
    reading that state yields an empty list: change capture must never mask
    the operation's own result or error.
    """
    if isinstance(result, Mapping):
        changes = result.get("changes")
        if isinstance(changes, list):
            return [dict(item) for item in changes if isinstance(item, Mapping)]
    if agent is None or config is None or not hasattr(agent, "get_state"):
        return []
    try:
        snapshot = agent.get_state(config)
    except Exception:  # noqa: BLE001 - capture is best-effort, never fatal
        return []
    values = getattr(snapshot, "values", None)
    if not isinstance(values, Mapping):
        return []
    changes = values.get("changes")
    if not isinstance(changes, list):
        return []
    return [dict(item) for item in changes if isinstance(item, Mapping)]
