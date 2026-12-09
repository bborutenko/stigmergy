# TUI

> Path: **`src/tui/`** (`app.py`, `stream.py`) + **`src/main.py`** · Textual terminal interface

**Status:** the **planner TUI is implemented**. The multi-agent run view described at the
end is **(planned)**.

---

## What it is

A terminal UI for the system, built on **Textual**. Today it is a chat-style front end
for the **Planner** agent: you type a goal, the planner streams its reasoning, calls
tools, and — through `ask_human` — can pause and ask you a question, which you answer in
the same input box.

The design splits an app-agnostic layer, the stream rendering, and the graph wiring:

- **`src/tui/app.py` — `TUIApp(App)`.** App-agnostic terminal shell: a `RichLog` chat area, a
  header, a bottom composer (status line + input), and a footer. Exposes
  `write_user` / `write_agent` / `write_error` / `write_system`, `set_status(text)` and
  `set_input_enabled(enabled, placeholder)`. Takes an `on_message` handler.
- **`src/tui/stream.py` — stream rendering.** Turns LangGraph output into chat lines on the
  worker thread: `StreamWriter` buffers tokens into whole lines, `get_field` / `preview` /
  `message_text` normalise messages and tool payloads, `format_interrupt` renders the
  `ask_human` question.
- **`src/main.py` — `StigmergyApp(TUIApp)`.** The wiring class: it owns the agent, the
  `thread_id`, the interrupt/resume mode switch, and the streaming worker. It is named for
  the whole system rather than the planner, since the builder and judger join the same run.

---

## Threading model

The Textual event loop stays free. The LangGraph planner runs in a worker thread:

- `_run_stream` is a `@work(thread=True, exclusive=True, group="planner")` worker that
  calls `agent.stream(payload, config, stream_mode=["messages", "updates"])`;
- every UI update is pushed back with `call_from_thread`;
- `invoke()` is never called on the event loop.

Tool calls are announced as `→ name(args)`; completed `ToolMessage`s are summarised as
`← tool: result`. Streaming text is buffered into whole lines by `StreamWriter`
(`src/tui/stream.py`).

---

## Interrupt / resume

`ask_human` calls `interrupt()`, which pauses the graph. The TUI turns that into a mode
switch on the same input box:

1. the question is rendered as `Question: …`, status becomes `awaiting your answer`, and
   the input is re-enabled;
2. the next input resumes the run with `Command(resume=text)` on the **same**
   `thread_id`;
3. a brand-new task mints a new `uuid4()` thread.

The pending question is read defensively from `state.interrupts`, then `task.interrupts`,
then `state.values["__interrupt__"]`, unwrapping pydantic or dict payloads.

States:

| State | Status line | Input |
|---|---|---|
| idle | `idle — type a task` | enabled, normal placeholder |
| running | `planner running...` (or `(resuming)`) | disabled |
| awaiting answer | `awaiting your answer` | enabled, answer placeholder |

---

## Error handling

`_run_stream` catches any exception from the graph, writes `Error: <Type>: <message>` into
the chat, and returns the UI to idle. The app never crashes silently on a graph error.
All payload methods pass text through `rich.markup.escape`, so agent/user text is never
interpreted as markup.

---

## Planned: multi-agent run view

The target TUI for the full system (Stage 7, `roadmap.md`) shows the whole run, not just
the planner chat. **None of this is wired into the TUI today**, and no run state exists
to feed it:

- **plan panel** — the `Plan` description, tasks and execution sequence;
- **graph panel** — the accepted `GraphManifest`: nodes, routes and bounded loops, plus
  the verification-ladder results and any `BuildFailure` diagnostics from the attempt;
- **execution panel** — live node-by-node progress of the dynamic graph, and the budget
  meter (steps / input tokens / output tokens against the declared ceiling);
- **verdict panel** — the Judger's `Verdict` and any discrepancies, with the loop-back
  attempt number.

The app-agnostic `TUIApp` layer is what makes this additive: the new panels are built on
the same streaming/status primitives, and `StigmergyApp` becomes one of several app
surfaces.

---

## Status: implemented vs. planned

**Implemented today**

- `TUIApp` shell and `StigmergyApp` planner chat.
- Threaded streaming, tool-call rendering, interrupt/resume, error containment.
- `textual>=8.2.8` dependency.
- Run command: `uv run python src/main.py`.

**Planned**

- Plan / graph / execution / verdict panels (Stage 7).
- Budget meter wired to the budget guard.

---

## Cross-references

- The planner it drives: [`planner.md`](./planner.md).
- The graph and verdict it will visualise: [`builder.md`](./builder.md),
  [`judger.md`](./judger.md).
- Delivery stage: [`roadmap.md`](../roadmap.md) Stage 7.
