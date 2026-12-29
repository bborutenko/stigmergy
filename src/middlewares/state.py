"""Agent state extended with the run's change log."""

from __future__ import annotations

import operator
from typing import Annotated, Any, NotRequired

from deepagents import DeepAgentState


class ChangesState(DeepAgentState):
    """Deep-agent state extended with the run's change log.

    The change state is a plain list of JSON-serialisable dicts, so it can
    travel through checkpoints and static-graph state without a custom
    serializer.
    """

    changes: Annotated[NotRequired[list[dict[str, Any]]], operator.add]
