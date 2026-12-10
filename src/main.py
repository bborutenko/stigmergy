"""Stigmergy TUI entry point.

Run from the repository root:

    uv run python src/main.py
    uv run python src/main.py --workspace /projects

Without ``--workspace`` the run works on the current directory; with it, the
agents' file tools, the custom tools' relative paths and the artifacts all move
to that folder. The workspace is set through ``WORKSPACE_ROOT`` before any
module reads settings.

The Textual event loop stays free: the compiled graph runs in a worker thread
and pushes every update back to the UI through ``call_from_thread``. The graph
is the whole static run (plan → build → execute → judge, retrying on failure),
not the planner alone; progress arrives as semantic events and is rendered by
``tui/phases.py``.

Known limit: the planner is a nested graph invoked inside the static graph's
``plan`` node, and LangGraph does not bubble an interrupt out of a nested
``invoke()`` — it returns it as ``__interrupt__`` data instead. An ``ask_human``
pause therefore does not pause this app yet; the resume path below is kept for
when that is wired.

The UI shell lives in ``tui/app.py`` and the stream rendering in
``tui/stream.py``; this module only wires the two to the graph.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Optional, Sequence
from uuid import uuid4

# Modules live under src/ (flat imports: config.*, planner.*, tui).
# Make `python src/main.py` and `python -m src.main` both work from the repo root.
_SRC = Path(__file__).resolve().parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from textual import work

from langchain_core.messages import AIMessageChunk, ToolMessage
from langgraph.types import Command

from config.logging import configure_logging, get_logger
from tui import TUIApp
from tui.phases import describe_event, is_phase_event
from tui.stream import StreamWriter, format_interrupt, get_field, message_text, preview

STATUS_IDLE = "waiting for a task"
STATUS_RUNNING = "Working…"
STATUS_AWAITING = "waiting for your answer"

logger = get_logger("main")


class StigmergyApp(TUIApp):
    """The stigmergy TUI wired to the compiled static graph, run in a worker.

    The graph runs every phase of a task: plan, build the task graph, execute
    it and judge the result, retrying from the plan while the attempt budget
    allows.
    """

    TITLE = "stigmergy"
    SUB_TITLE = "run"

    def __init__(
        self, agent: Any = None, startup_lines: Sequence[str] = ()
    ) -> None:
        super().__init__(
            on_message=self.handle_message, startup_lines=startup_lines
        )
        self._agent = agent
        self.thread_id: Optional[str] = None
        self.awaiting_answer = False
        self._announced_tools: set[tuple[Any, Any]] = set()

    # ----- agent -----

    @property
    def agent(self) -> Any:
        """The compiled static graph, imported lazily (import is slow)."""
        if self._agent is None:
            from graph import build_default_graph

            self._agent = build_default_graph()
        return self._agent

    # ----- input dispatch (UI thread) -----

    async def handle_message(self, user_text: str) -> None:
        if self.awaiting_answer and self.thread_id is not None:
            self.awaiting_answer = False
            self._begin_run("Continuing…")
            self._run_stream(user_text, self.thread_id, resume=True)
            return

        self.thread_id = str(uuid4())
        self._begin_run(STATUS_RUNNING)
        self._run_stream(user_text, self.thread_id, resume=False)

    def _begin_run(self, status: str) -> None:
        self._announced_tools.clear()
        self.set_status(status)
        self.set_input_enabled(False, placeholder="Working…")

    def on_mount(self) -> None:
        # TUIApp.on_mount runs on its own (Textual dispatches the MRO handlers).
        self.set_status(STATUS_IDLE)

    # ----- graph run (worker thread) -----

    @work(thread=True, exclusive=True, group="run")
    def _run_stream(self, text: str, thread_id: str, resume: bool) -> None:
        config = {"configurable": {"thread_id": thread_id}}
        logger.info(
            "run started thread_id=%s resume=%s", thread_id, resume,
            extra={"run_id": thread_id},
        )
        writer = StreamWriter(self)
        payload: Any
        if resume:
            payload = Command(resume=text)
        else:
            # Imported here: the graph package pulls in LangGraph and the
            # builder, which the shell does not need until a task is run.
            from graph import initial_state

            payload = initial_state(text)

        try:
            stream = self.agent.stream(
                payload, config, stream_mode=["messages", "updates", "custom"]
            )
            for item in stream:
                if isinstance(item, tuple) and len(item) == 2:
                    mode, data = item
                    if mode == "messages":
                        self._consume_message(data, writer)
                    elif mode == "updates":
                        self._consume_update(data, writer)
                    elif mode == "custom":
                        self._consume_custom(data, writer)
        except Exception as exc:  # the graph must never take the app down
            # The one place this run's exception is logged; the UI gets its
            # short message, the log gets the traceback.
            logger.exception(
                "run failed thread_id=%s", thread_id,
                extra={"run_id": thread_id},
            )
            writer.flush()
            self.call_from_thread(self.write_error, f"{type(exc).__name__}: {exc}")
            self.call_from_thread(self._run_finished, None)
            return

        logger.info(
            "run finished thread_id=%s resume=%s", thread_id, resume,
            extra={"run_id": thread_id},
        )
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

    # ----- progress events -----

    def _consume_custom(self, data: Any, writer: StreamWriter) -> None:
        """Hand one semantic progress event to the UI thread."""
        if not isinstance(data, dict):
            return
        writer.flush()
        self.call_from_thread(self._show_progress, data)

    def _show_progress(self, event: dict) -> None:
        """Render one progress event: status line always, chat line when new.

        A step that has *finished* only updates the status line: one chat line
        per running step is useful, one per completed step would bury the
        agent's own output. Phase ends are rare and worth a line each.
        """
        label = describe_event(event)
        self.set_status(label)
        if is_phase_event(event) or event.get("status") == "started":
            self.write_system(label)

    # ----- interrupts -----

    def _pending_question(self, config: dict) -> Optional[str]:
        """Return the interrupt question(s) of the finished run, if any."""
        try:
            state = self.agent.get_state(config)
        except Exception:
            # Inspection failing is not a run failure: record it and report no
            # question, without logging the question/payload itself.
            thread_id = (config.get("configurable") or {}).get("thread_id")
            logger.exception(
                "interrupt inspection failed thread_id=%s", thread_id,
                extra={"run_id": str(thread_id) if thread_id else "-"},
            )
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
            self.set_input_enabled(
                True, placeholder="Answer the question and press Enter…"
            )
        else:
            self.awaiting_answer = False
            self.set_status(STATUS_IDLE)
            self.set_input_enabled(True)


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse the command line.

    One option: the folder the run works on. It defaults to ``WORKSPACE_ROOT``
    if that is set, and otherwise to the current directory — so running with no
    arguments keeps working from the repository root.
    """
    parser = argparse.ArgumentParser(
        description="stigmergy — terminal interface for a multi-agent run"
    )
    parser.add_argument(
        "--workspace",
        metavar="PATH",
        default=os.environ.get("WORKSPACE_ROOT", "."),
        help=(
            "folder the system works in (defaults to WORKSPACE_ROOT or the "
            "current directory)"
        ),
    )
    return parser.parse_args(argv)


def main() -> None:
    args = parse_args(sys.argv[1:])
    workspace = Path(args.workspace).expanduser().resolve()
    if not workspace.is_dir():
        print(f"Error: working folder not found: {args.workspace}", file=sys.stderr)
        raise SystemExit(2)

    # Must be set before any module reads settings: the agents' backend and the
    # artifact store take their root from WORKSPACE_ROOT when they are built.
    os.environ["WORKSPACE_ROOT"] = str(workspace)

    # Only after the workspace is known valid and set: an invalid workspace
    # exits above without creating a log, and settings read WORKSPACE_ROOT.
    configure_logging(workspace)
    StigmergyApp(startup_lines=(f"Working folder: {workspace}",)).run()


if __name__ == "__main__":
    main()
