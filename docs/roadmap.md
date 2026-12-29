# Roadmap — stigmergy

> **What this is.** The order in which the system is built, from what exists today to the
> four-agent hybrid graph, plus what is explicitly **deferred or excluded**.
>
> **Legend:** each stage states what it *delivers*, what it *depends on*, and its
> **status**. `implemented` = in `src/` today; **(planned)** = designed, not yet built;
> **(deferred)** = intentionally postponed.
>
> **Language:** English.

---

## 1. Starting point (implemented)

| Component | What it does | Status |
|---|---|---|
| `src/contracts/` | Pure pydantic contracts: `Plan`, `Task`, `NodeResult`, `NodeBudget`, `NodeManifest`, `RouteManifest`, `GraphManifest`, `Rung`, `Diagnostic`, `CheckResult`, `BuildFailure`. Imports no framework and needs no API key. | implemented |
| `src/workflow/` | The authoring DSL a generated `graph.py` imports: `Workflow`, `node`, `route`, `entry`, `build`, `END`, `validate_manifest`; plus `launcher.py`, the sandbox entrypoint. | implemented |
| `src/sandbox/` | Runs one authoring attempt in an isolated child: `python -I`, scrubbed env, no API key, CPU and wall-clock limits, network deny on macOS. | implemented |
| `src/builder/` | The Builder: `BuildSession`, seven tools, the five-rung check ladder, `GeneralNodeFactory`/`FakeNodeFactory`, the compiler, the system prompt. | build phase implemented |
| `src/storage/` | `Store` protocol + `SQLiteStore` (`sqlite.py`): runs, attempts, plans, tasks, graph sources/checks/manifests, failures, reports, verdicts and artifacts in one SQLite file. | implemented |
| `src/planner/` | Planner agent on `deepagents`, structured `Plan` via `ToolStrategy`, with built-in file tools + `search`, `fetch_url`, `run_query`, `ask_human`. | implemented |
| `src/tui/` (`app.py`, `stream.py`) + `src/main.py` | Textual terminal UI for the planner, threaded runs, interrupt/resume. | implemented |
| `src/general/` | General execution template: `build_general_agent(*, instructions, output_schema)` returning a structured `NodeResult`; default `general` instance. | template implemented |
| `src/judger/` | Empty placeholder package. | placeholder |
| `src/settings.py` | Provider/model/API-key and build settings from `.env`. | implemented |
| `tests/` + `pytest.ini` | 159 tests across contracts, workflow, sandbox, checks, compiler, session and tools. | implemented |

The planner emits a structured `Plan`, and the static graph persists it to SQLite. The
Builder can author, validate and accept a graph.

---

## 2. Delivery order

Stages are ordered by dependency. Each stage is independently testable.

### Stage 0 — Contracts (implemented)

**Delivers:** the shared pydantic models in `src/contracts/`, importable in a bare
interpreter with no framework and no `.env`.

**Depends on:** —.

**Exit criteria:** `from contracts import Plan, NodeResult, GraphManifest` works without
`langchain`, `langgraph`, `deepagents` or `settings`.

---

### Stage 0b — Workflow DSL, sandbox, compiler (implemented)

**Delivers:** the `workflow` authoring library; the launcher that executes a generated
file with `importlib` and no `sys.path` pollution; `run_authoring` with its isolation and
timeout; `compile_manifest`.

**Depends on:** Stage 0.

**Exit criteria:** a model-style `graph.py` run through the sandbox yields a
`GraphManifest`; a syntax error, a denied import or a network call becomes a diagnostic,
not a crash in the parent.

---

### Stage 1 — Structured Planner (implemented)

**Delivers:** the Planner emits a structured `Plan` (description / tasks / sequence)
instead of prose, through `ToolStrategy(Plan)`. The static graph persists the plan and
its tasks to SQLite.

**Depends on:** Stage 0.

**Exit criteria (met):** the planner returns a validated `Plan`; a run leaves a `plans`
row and one `tasks` row per task.

---

### Stage 2 — Builder build phase (implemented)

**Delivers:** `BuildSession`, the seven Builder tools, the five-rung ladder (`source`,
`author`, `structure`, `compile`, `dry_run`), acceptance and `BuildFailure` persistence.

**Depends on:** Stages 0, 0b, 1.

**Exit criteria (met):** for a multi-task plan the Builder writes `graph.py`, repairs it
from diagnostics, passes a deterministic dry run, and persists the source, checks and
manifest in SQLite (with `plan.json`, `graph.py`, `checks.json` and `manifest.json`
mirrored in the `artifacts` table).

---

### Stage 3 — Dynamic-graph execution (planned)

**Delivers:** `run_graph` — execute an accepted `GraphManifest` with `GeneralNodeFactory`,
one real General instance per node, and collect the result.

**Depends on:** Stage 2.

**Exit criteria:** a trivial two-node graph executes end to end and produces a
`RunReport`.

---

### Stage 4 — Budget guard (planned)

**Delivers:** enforcement of the declared `max_steps` / `max_input_tokens` /
`max_output_tokens` during execution. A breach aborts the graph and ends the run with
`budget_exceeded`.

**Depends on:** Stage 3.

**Exit criteria:** a graph rigged to exceed its step budget exits with
`reason = budget_exceeded` and no Judger verdict.

---

### Stage 5 — Static graph + Judger (planned)

**Delivers:** the static LangGraph with `planner_builder` and `judger`, the conditional
edge that loops a failing `Verdict` back, and the use of `BUILD_MAX_ATTEMPTS` as the
per-build retry allowance.

**Depends on:** Stages 1–4.

**Exit criteria:** the graph runs `planner_builder → judger`; a manufactured failing
verdict loops the run back; a passing verdict ends it.

---

### Stage 6 — Full loop (planned)

**Delivers:** the complete cycle — plan → build → execute → judge — where a failing
Judger loops back with the discrepancies until the verdict passes or a terminal failure
occurs.

**Depends on:** Stages 1–5.

**Exit criteria:** an end-to-end run on a small real task passes the Judger; an
incomplete plan fails, loops, and passes on the second attempt.

---

### Stage 7 — Multi-agent TUI (planned)

**Delivers:** the terminal UI shows the whole run — planner output, the compiled graph,
the execution and the verdict — not just the planner chat.

**Depends on:** Stage 6.

---

## 3. Deferred / excluded

| Item | Why deferred | Where recorded |
|---|---|---|
| Automatic recovery from a budget breach | v1 deliberately ends the run with an error; re-planning under a larger budget is future work | `ADR-4`, `ADR-10` |
| Routing a budget breach to the Judger | same | `ADR-4` |
| Distributed execution of the dynamic graph | single-host v1 keeps the sandbox simple | `ARCHITECTURE.md` §2 |
| Multi-user / multi-tenant sandbox isolation | out of scope; the sandbox isolates a process, not users | `components/sandbox.md` |
| Self-modification of the static graph | the outer graph is fixed by design | `ADR-1` |
| Persisting the dynamic graph's *compiled* object | only the manifest is persisted; the graph is recompiled per run | `components/storage.md` |
| Per-node skill restriction below the shared envelope | declared and validated, but every General instance still receives the same tools | `components/general-agent.md` |

---

## 4. Status summary

```text
Stage 0   Contracts                  ✓ implemented
Stage 0b  Workflow DSL + sandbox     ✓ implemented
Stage 1   Structured Planner         ✓ implemented
Stage 2   Builder build phase        ✓ implemented
Stage 3   Dynamic-graph execution    ▢ planned
Stage 4   Budget guard               ▢ planned
Stage 5   Static graph + Judger      ▢ planned
Stage 6   Full loop                  ▢ planned
Stage 7   Multi-agent TUI            ▢ planned      (planner TUI: ✓ implemented)
```
