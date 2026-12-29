"""The shared logger for the static graph package.

Every static-graph module logs through this logger so the logger name stays
``stigmergy.graph.static`` regardless of which submodule emits the record.
"""

from __future__ import annotations

from config.logging import get_logger

logger = get_logger("graph.static")
