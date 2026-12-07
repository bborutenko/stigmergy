"""Planner TUI entry point.

Run from the repository root:

    uv run python src/main.py

The Textual event loop stays free: the LangGraph planner runs in a worker
thread and pushes every update back to the UI through ``call_from_thread``.
When the graph pauses on ``ask_human`` (a langgraph interrupt), the question is
shown in the chat and the next input is sent back as ``Command(resume=...)`` on
the same thread.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Optional
from uuid import uuid4

# Modules live flat under src/ (flat imports: settings, planner.*, tui).
# Make `python src/main.py` and `python -m src.main` both work from the repo root.
_SRC = Path(__file__).resolve().parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from textual import work

from langchain_core.messages import AIMessageChunk, ToolMessage
from langgraph.types import Command

from tui import TUIApp

STATUS_IDLE = "idle — type a task"
STATUS_RUNNING = "planner running..."
STATUS_AWAITING = "awaiting your answer"


def _get(obj: Any, name: str, default: Any = None) -> Any:
    """Read a field from a pydantic object or a plain dict."""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _short(text: str, limit: int = 160) -> str:
    """Collapse whitespace and truncate a value for one-line display."""
    collapsed = " ".join(str(text).split())
    return collapsed if len(collapsed) <= limit else collapsed[: limit - 1] + "…"


def _message_text(message: Any) -> str:
    """Extract plain text from a string or a list of content blocks."""
    content = _get(message, "content", "")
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


class _StreamWriter:
    """Turns a token stream into whole chat lines (thread side)."""

    def __init__(self, ui: "PlannerApp") -> None:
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


class PlannerApp(TUIApp):
    """TUIApp + the LangGraph planner, in a background worker thread."""

    TITLE = "stigmergy"
    SUB_TITLE = "planner"

    def __init__(self, agent: Any = None) -> None:
        super().__init__(on_message=self.handle_message)
        self._agent = agent
        self.thread_id: Optional[str] = None
        self.awaiting_answer = False
        self._announced_tools: set[tuple[Any, Any]] = set()

    # ----- agent -----

    @property
    def agent(self) -> Any:
        """The compiled planner graph, imported lazily (import is slow)."""
        if self._agent is None:
            from planner import planner_agent

            self._agent = planner_agent
        return self._agent

    # ----- input dispatch (UI thread) -----

    async def handle_message(self, user_text: str) -> None:
        if self.awaiting_answer and self.thread_id is not None:
            self.awaiting_answer = False
            self._begin_run(STATUS_RUNNING + " (resuming)")
            self._run_stream(user_text, self.thread_id, resume=True)
            return

        self.thread_id = str(uuid4())
        self._begin_run(STATUS_RUNNING)
        self._run_stream(user_text, self.thread_id, resume=False)

    def _begin_run(self, status: str) -> None:
        self._announced_tools.clear()
        self.set_status(status)
        self.set_input_enabled(False, placeholder="Planner is working...")

    def on_mount(self) -> None:
        # TUIApp.on_mount runs on its own (Textual dispatches the MRO handlers).
        self.set_status(STATUS_IDLE)

    # ----- graph run (worker thread) -----

    @work(thread=True, exclusive=True, group="planner")
    def _run_stream(self, text: str, thread_id: str, resume: bool) -> None:
        config = {"configurable": {"thread_id": thread_id}}
        payload: Any
        if resume:
            payload = Command(resume=text)
        else:
            payload = {"messages": [{"role": "user", "content": text}]}

        writer = _StreamWriter(self)
        try:
            stream = self.agent.stream(payload, config, stream_mode=["messages", "updates"])
            for item in stream:
                if isinstance(item, tuple) and len(item) == 2:
                    mode, data = item
                    if mode == "messages":
                        self._consume_message(data, writer)
                    elif mode == "updates":
                        self._consume_update(data, writer)
        except Exception as exc:  # the graph must never take the app down
            writer.flush()
            self.call_from_thread(self.write_error, f"{type(exc).__name__}: {exc}")
            self.call_from_thread(self._run_finished, None)
            return

        writer.flush()
        self.call_from_thread(self._run_finished, self._pending_question(config))

    def _consume_message(self, data: Any, writer: _StreamWriter) -> None:
        if not (isinstance(data, tuple) and len(data) == 2):
            return
        chunk = data[0]
        if not isinstance(chunk, AIMessageChunk):
            return

        if _get(chunk, "tool_call_chunks"):
            writer.flush()
            self._announce_tools(chunk)
            return

        text = _message_text(chunk)
        if text:
            writer.push(text)

    def _announce_tools(self, chunk: Any) -> None:
        message_id = _get(chunk, "id")
        for call in _get(chunk, "tool_call_chunks") or ():
            name = _get(call, "name")
            if not name:
                continue
            key = (message_id, _get(call, "index"))
            if key in self._announced_tools:
                continue
            self._announced_tools.add(key)
            args = _get(call, "args") or ""
            label = f"{name}({_short(args, 60)})" if args else f"{name}()"
            self.call_from_thread(self.write_system, f"→ {label}")

    def _consume_update(self, data: Any, writer: _StreamWriter) -> None:
        if not isinstance(data, dict):
            return
        for node, update in data.items():
            if node == "__interrupt__" or not isinstance(update, dict):
                continue
            for message in update.get("messages") or ():
                if isinstance(message, ToolMessage):
                    writer.flush()
                    name = message.name or "tool"
                    result = _short(_message_text(message), 400)
                    self.call_from_thread(self.write_system, f"← {name}: {result}")

    # ----- interrupts -----

    def _pending_question(self, config: dict) -> Optional[str]:
        """Return the interrupt question(s) of the finished run, if any."""
        try:
            state = self.agent.get_state(config)
        except Exception:
            return None

        interrupts: list[Any] = list(_get(state, "interrupts") or ())
        if not interrupts:
            for task in _get(state, "tasks") or ():
                interrupts.extend(_get(task, "interrupts") or ())
        if not interrupts:
            values = _get(state, "values") or {}
            if isinstance(values, dict):
                interrupts.extend(values.get("__interrupt__") or ())

        questions = []
        for item in interrupts:
            question = _format_interrupt(_get(item, "value"))
            if question:
                questions.append(question)
        return "\n".join(questions) if questions else None

    # ----- run completion (UI thread) -----

    def _run_finished(self, question: Optional[str]) -> None:
        if question:
            self.awaiting_answer = True
            self.write_prompt(question)
            self.set_status(STATUS_AWAITING)
            self.set_input_enabled(True, placeholder="Answer the question and press Enter...")
        else:
            self.awaiting_answer = False
            self.set_status(STATUS_IDLE)
            self.set_input_enabled(True)


def _format_interrupt(value: Any) -> str:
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


def main() -> None:
    PlannerApp().run()


if __name__ == "__main__":
    main()
