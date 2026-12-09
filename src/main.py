"""Stigmergy TUI entry point.

Run from the repository root:

    uv run python src/main.py

The Textual event loop stays free: the compiled graph runs in a worker thread
and pushes every update back to the UI through ``call_from_thread``. When the
graph pauses on ``ask_human`` (a langgraph interrupt), the question is shown in
the chat and the next input is sent back as ``Command(resume=...)`` on the same
thread.

The UI shell lives in ``tui/app.py`` and the stream rendering in
``tui/stream.py``; this module only wires the two to the graph.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Optional
from uuid import uuid4

# Modules live under src/ (flat imports: settings, planner.*, tui).
# Make `python src/main.py` and `python -m src.main` both work from the repo root.
_SRC = Path(__file__).resolve().parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from textual import work

from langchain_core.messages import AIMessageChunk, ToolMessage
from langgraph.types import Command

from tui import TUIApp
from tui.stream import StreamWriter, format_interrupt, get_field, message_text, preview

STATUS_IDLE = "idle — type a task"
STATUS_RUNNING = "planner running..."
STATUS_AWAITING = "awaiting your answer"


class StigmergyApp(TUIApp):
    """The stigmergy TUI wired to the compiled graph, run in a worker thread.

    Named for the system rather than the planner: today only the planner graph
    runs here, but the builder and judger are part of the same run.
    """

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

        writer = StreamWriter(self)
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

    def _consume_message(self, data: Any, writer: StreamWriter) -> None:
        if not (isinstance(data, tuple) and len(data) == 2):
            return
        chunk = data[0]
        if not isinstance(chunk, AIMessageChunk):
            return

        if get_field(chunk, "tool_call_chunks"):
            writer.flush()
            self._announce_tools(chunk)
            return

        text = message_text(chunk)
        if text:
            writer.push(text)

    def _announce_tools(self, chunk: Any) -> None:
        message_id = get_field(chunk, "id")
        for call in get_field(chunk, "tool_call_chunks") or ():
            name = get_field(call, "name")
            if not name:
                continue
            key = (message_id, get_field(call, "index"))
            if key in self._announced_tools:
                continue
            self._announced_tools.add(key)
            args = get_field(call, "args") or ""
            label = f"{name}({preview(args, 60)})" if args else f"{name}()"
            self.call_from_thread(self.write_system, f"→ {label}")

    def _consume_update(self, data: Any, writer: StreamWriter) -> None:
        if not isinstance(data, dict):
            return
        for node, update in data.items():
            if node == "__interrupt__" or not isinstance(update, dict):
                continue
            for message in update.get("messages") or ():
                if isinstance(message, ToolMessage):
                    writer.flush()
                    name = message.name or "tool"
                    result = preview(message_text(message), 400)
                    self.call_from_thread(self.write_system, f"← {name}: {result}")

    # ----- interrupts -----

    def _pending_question(self, config: dict) -> Optional[str]:
        """Return the interrupt question(s) of the finished run, if any."""
        try:
            state = self.agent.get_state(config)
        except Exception:
            return None

        interrupts: list[Any] = list(get_field(state, "interrupts") or ())
        if not interrupts:
            for task in get_field(state, "tasks") or ():
                interrupts.extend(get_field(task, "interrupts") or ())
        if not interrupts:
            values = get_field(state, "values") or {}
            if isinstance(values, dict):
                interrupts.extend(values.get("__interrupt__") or ())

        questions = []
        for item in interrupts:
            question = format_interrupt(get_field(item, "value"))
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


def main() -> None:
    StigmergyApp().run()


if __name__ == "__main__":
    main()
