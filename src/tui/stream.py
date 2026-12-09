"""Stream rendering — turn LangGraph output into chat lines.

Everything here runs on the worker thread (the graph run) and reaches the UI
only through ``call_from_thread``, so nothing in this module touches widgets
directly or blocks the event loop.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .app import TUIApp

__all__ = [
    "StreamWriter",
    "format_interrupt",
    "get_field",
    "message_text",
    "preview",
]


def get_field(obj: Any, name: str, default: Any = None) -> Any:
    """Read a field from a pydantic object or a plain dict."""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def preview(text: str, limit: int = 160) -> str:
    """Collapse whitespace and truncate a value for one-line display."""
    collapsed = " ".join(str(text).split())
    return collapsed if len(collapsed) <= limit else collapsed[: limit - 1] + "…"


def message_text(message: Any) -> str:
    """Extract plain text from a string or a list of content blocks."""
    content = get_field(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                parts.append(str(block.get("text", "")))
        return "".join(parts)
    return "" if content is None else str(content)


def format_interrupt(value: Any) -> str:
    """Render an interrupt payload (the ask_human question) as plain text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for key in ("question", "message", "prompt", "value"):
            if isinstance(value.get(key), str):
                return value[key].strip()
        return json.dumps(value, ensure_ascii=False)
    return str(value).strip()


class StreamWriter:
    """Turns a token stream into whole chat lines (thread side)."""

    def __init__(self, ui: TUIApp) -> None:
        self._ui = ui
        self._buffer = ""
        self._started = False

    def push(self, text: str) -> None:
        self._buffer += text
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            self._emit(line)

    def flush(self) -> None:
        line, self._buffer = self._buffer, ""
        self._emit(line)

    def _emit(self, line: str) -> None:
        if not line.strip():
            return
        target = self._ui.write_agent if not self._started else self._ui.write_agent_continuation
        self._started = True
        self._ui.call_from_thread(target, line)
