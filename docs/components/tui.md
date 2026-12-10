# TUI

> Path: **`src/tui/`** (`app.py`, `stream.py`, `phases.py`) + **`src/main.py`** · Textual terminal interface

**Status:** the **multi-agent run view is implemented**: the TUI runs the whole static
graph (plan → build → execute → judge) and shows its progress in English. The richer
per-panel view described at the end is **(planned)**.

---

## What it is

A terminal UI for the system, built on **Textual**. It is a chat-style front end for a
whole run: you type a goal, the planner streams its reasoning, and the run then builds
the task graph, executes it and judges the result — retrying from planning while the
attempt budget allows. The planner can still call `ask_human`, but an interrupt inside
the nested planner graph does not pause the static graph yet (see the limitation below).

The design splits an app-agnostic layer, the stream rendering, the progress labels, and
the graph wiring:

- **`src/tui/app.py` — `TUIApp(App)`.** App-agnostic terminal shell: a `RichLog` chat area, a
  header, a bottom composer (status line + input), and a footer. Exposes
  `write_user` / `write_agent` / `write_error` / `write_system`, `set_status(text)` and
  `set_input_enabled(enabled, placeholder)`. Takes an `on_message` handler and optional
  `startup_lines` written into the chat when the app mounts.
- **`src/tui/stream.py` — stream rendering.** Turns LangGraph output into chat lines on the
  worker thread: `StreamWriter` buffers tokens into whole lines, `get_field` / `preview` /
  `message_text` normalise messages and tool payloads, `format_interrupt` renders the
  `ask_human` question.
- **`src/tui/phases.py` — progress labels.** Pure `describe_event(event) -> str` over the
  graph's custom event dicts; English, friendly, no code identifiers. Also
  `is_phase_event(event)`. Imports nothing from the graph or the agents, so the TUI stays
  importable without building one.
- **`src/main.py` — `StigmergyApp(TUIApp)`.** The wiring class: it owns the compiled static
  graph, the `thread_id`, the interrupt/resume mode switch, and the streaming worker.

---

## Working folder

The run is rooted in a workspace, chosen with `--workspace PATH` (or the `WORKSPACE_ROOT`
environment variable, which is the default for the flag). `src/main.py` resolves it, sets
`WORKSPACE_ROOT` before any agent is built, and writes one line at startup — `Working
folder: <path>` — through `write_system`, so the folder a run touched is always visible.

Inside the agents, that root is a `LocalShellBackend(root_dir=workspace_root(),
virtual_mode=True)` (`src/workspace.py`): the built-in file tools then read and write the
real folder, with the root as the whole filesystem, so `..` and absolute paths cannot
leave it. Shell execution is not a way around this — every harness profile excludes the
`execute` tool. The same root seeds the artifact store, which writes to
`<workspace>/.stigmergy/runs`.

---

## Threading model

The Textual event loop stays free. The LangGraph run walks the static graph in a worker
thread:

- `_run_stream` is a `@work(thread=True, exclusive=True, group="run")` worker that
  calls `agent.stream(initial_state(goal), config, stream_mode=["messages", "updates", "custom"])`;
- every UI update is pushed back with `call_from_thread`;
- `invoke()` is never called on the event loop.

Tool calls are announced as `→ name(args)`; completed `ToolMessage`s are summarised as
`← tool: result`. Streaming text is buffered into whole lines by `StreamWriter`
(`src/tui/stream.py`).

---

## Progress display

The graph emits semantic custom events (`src/events.py`), shaped
`{"kind": "phase"|"node", "name": str, "status": "started"|"finished"|"failed",
"detail": str}`. `src/main.py` consumes the `"custom"` stream mode and renders each
event through `tui.phases.describe_event`:

- a **started** event updates the status line and writes one dim chat line;
- a **finished**/**failed** event writes a chat line for a phase; for a dynamic step it
  only updates the status line, so a long run does not bury the agent's text;
- a phase `detail` of `"attempt N"` with `N > 1` becomes a retry label
  ("Refining the plan (attempt 2)…").

The labels are English and free of code terms:

| Event | Line |
|---|---|
| plan started | `Planning…` (retry: `Refining the plan (attempt 2)…`) |
| plan finished / failed | `Plan ready` / `Could not produce a plan` |
| build started | `Building the task graph…` |
| build finished / failed | `Task graph ready` / `Could not build the task graph` |
| execute started | `Executing…` |
| execute finished / failed | `Execution finished` / `Execution interrupted` |
| judge started | `Reviewing the result…` |
| judge finished / failed | `Review finished` / `Review failed` |
| step started | `Running step: {name}` |
| step finished / failed | `Step {name} finished` / `Step {name} failed` |
| anything unknown | `Working…` |

The input placeholder describes the whole run: "Hi! Describe a task — I'll plan it,
build a task graph, run it and review the result." While a run is active it becomes
`Working…`.

---

## Interrupt / resume

`ask_human` calls `interrupt()`. In the planner-only TUI that paused the run and the
question took over the input box. **Known limitation:** the planner now runs as a nested
graph inside the static graph, and LangGraph does not bubble an interrupt out of a nested
`invoke()` — it returns it as `__interrupt__` data instead. So an `ask_human` pause does
not pause the whole run yet, and the resume path below is retained but not reachable from
a normal run:

1. the question is rendered as `Question: …`, status becomes `waiting for your answer`,
   and the input is re-enabled;
2. the next input resumes the run with `Command(resume=text)` on the **same**
   `thread_id`;
3. a brand-new task mints a new `uuid4()` thread, and `initial_state(goal)` seeds it.

The pending question is read defensively from `state.interrupts`, then `task.interrupts`,
then `state.values["__interrupt__"]`, unwrapping pydantic or dict payloads.

States:

| State | Status line | Input |
|---|---|---|
| idle | `waiting for a task` | enabled, normal placeholder |
| running | `Working…` (then the latest phase/step label) | disabled |
| awaiting answer | `waiting for your answer` | enabled, answer placeholder |

---

## Error handling

`_run_stream` catches any exception from the graph, writes `Error: <Type>: <message>` into
the chat, and returns the UI to idle. The app never crashes silently on a graph error.
All payload methods pass text through `rich.markup.escape`, so agent/user text is never
interpreted as markup.

---

## Planned: multi-agent run view

The target TUI for the full system (Stage 7, `roadmap.md`) shows the whole run in
panels. The run itself is wired and reports progress as chat lines today; the panels
below are **not built yet**:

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

- `TUIApp` shell and `StigmergyApp` wiring to the static graph.
- Threaded streaming, progress labels (`src/tui/phases.py`), tool-call rendering,
  interrupt/resume plumbing, error containment.
- `textual>=8.2.8` dependency.
- Run command: `uv run python src/main.py`.

**Planned**

- A real pause for the planner's `ask_human` inside the static graph.
- Plan / graph / execution / verdict panels (Stage 7).
- Budget meter wired to the budget guard.

---

## Cross-references

- The planner it drives: [`planner.md`](./planner.md).
- The graph and verdict it will visualise: [`builder.md`](./builder.md),
  [`judger.md`](./judger.md).
- Delivery stage: [`roadmap.md`](../roadmap.md) Stage 7.
