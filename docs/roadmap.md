# Roadmap — stigmergy

> **What this is.** A **target-state roadmap**: the order in which the system is built,
> from what exists today to the four-agent hybrid graph, plus what is explicitly
> **deferred or excluded**.
>
> **Legend:** each stage states what it *delivers*, what it *depends on*, and its
> **status**. `implemented` = in `src/` today; **(planned)** = designed, not yet built;
> **(deferred)** = intentionally postponed.
>
> **Language:** English.

---

## 1. Starting point (implemented)

What exists in the repository today:

| Component | What it does | Status |
|---|---|---|
| `src/planner/` | Planner agent on `deepagents`, OpenRouter-backed, with built-in file tools + `search`, `fetch_url`, `run_query`, `ask_human`. | implemented |
| `src/planner/prompts.py` | Planner system prompt (GOAL/STEPS/NOTES output). | implemented |
| `src/tui/` (`app.py`, `stream.py`) + `src/main.py` | Textual terminal UI for the planner, threaded runs, interrupt/resume. | implemented |
| `src/judger/` | Empty placeholder package (four empty files). | placeholder |
| `src/settings.py` | Provider/model/API-key configuration from `.env`. | implemented |

The planner currently answers in prose. The roadmap turns it into a structured planner
whose output drives a real execution graph.

---

## 2. Delivery order

Stages are ordered by dependency. Each stage is independently testable.

### Stage 0 — Contracts and storage (**planned**)

**Delivers:** the stable data contracts (`Plan`, `Task`, `GraphSpec`, `RunReport`,
`Verdict`) and the local SQLite store with its tables and lifecycle.

**Why first:** every agent hand-off is one of these contracts. Defining them before
writing any agent prevents the agents from agreeing only "by convention".

**Depends on:** —.

---

### Stage 1 — Structured Planner + persistence (**planned**)

**Delivers:** the Planner emits a structured `Plan` (description / tasks / sequence)
instead of prose, and persists its tasks to SQLite before handing off.

**Depends on:** Stage 0.

**Exit criteria:** a run leaves a `plans` row and one `tasks` row per task; the tasks
carry their full descriptions and relevant documents.

---

### Stage 2 — Static graph + Judger shell (**planned**)

**Delivers:** the static LangGraph with the two nodes `planner_builder` and `judger`, and
the conditional edge that loops a failing `Verdict` back to `planner_builder`. The Judger
initially returns a pass/fail based on the presence and shape of a `RunReport` (no real
execution yet).

**Depends on:** Stage 1.

**Exit criteria:** the graph runs `planner_builder → judger`; a manufactured failing
verdict loops the run back; a passing verdict ends it.

---

### Stage 3 — Builder: GraphSpec compilation (**planned**)

**Delivers:** the Builder translates `Plan.plan` into a `GraphSpec` — nodes, edges,
conditional edges (loops), and a per-node General-agent configuration — and persists the
spec. No execution yet.

**Depends on:** Stage 2.

**Exit criteria:** for a multi-step plan with a verification step, the Builder emits a
spec whose nodes match the plan's steps and whose loop covers the retry case.

---

### Stage 4 — General agent + sandbox (**in progress**)

**Delivers:** the General agent template with dynamic, per-node skills, and the sandbox
that runs the dynamic graph with an explicit tool allow-list, network policy and
resource limits. The template itself (`src/general/`) is implemented; the sandbox is not.

**Depends on:** Stage 3.

**Exit criteria:** a trivial two-node dynamic graph executes end to end in the sandbox
and produces a `RunReport`.

---

### Stage 5 — Budget guard (**planned**)

**Delivers:** the Builder estimates `max_steps` / `max_input_tokens` / `max_output_tokens`
before launch and enforces them during execution. A breach aborts the dynamic graph and
ends the run with `budget_exceeded`.

**Depends on:** Stage 4.

**Exit criteria:** a graph rigged to exceed its step budget exits with
`reason = budget_exceeded` and no Judger verdict.

---

### Stage 6 — Full loop (**planned**)

**Delivers:** the complete cycle — plan → persist → build → execute → judge — where a
failing Judger loops back to `planner_builder` with the discrepancies and the cycle
repeats until the verdict passes or a terminal failure occurs.

**Depends on:** Stages 1–5.

**Exit criteria:** an end-to-end run on a small real task passes the Judger; a run with a
deliberately incomplete plan fails, loops, and passes on the second attempt after the
Planner receives the verdict.

---

### Stage 7 — Multi-agent TUI (**planned**)

**Delivers:** the terminal UI shows the whole run — planner output, the compiled graph,
the dynamic execution, and the verdict — not just the planner chat.

**Depends on:** Stage 6.

---

## 3. Deferred / excluded

| Item | Why deferred | Where recorded |
|---|---|---|
| Automatic recovery from a budget breach | v1 deliberately ends the run with an error; re-planning under a larger budget is future work | `ADR-4` |
| Routing a budget breach to the Judger | same | `ADR-4` |
| Distributed execution of the dynamic graph | single-host v1 keeps the sandbox simple | `ARCHITECTURE.md` §2 |
| Multi-user / multi-tenant sandbox isolation | out of scope; the sandbox isolates a process, not users | `components/sandbox.md` |
| Self-modification of the static graph | the outer graph is fixed by design | `ADR-1` |
| Persisting the dynamic graph's *compiled* object | only the `GraphSpec` is persisted; the compiled graph is rebuilt per run | `components/storage.md` |

---

## 4. Status summary

```text
Stage 0  Contracts + SQLite         ▢ planned
Stage 1  Structured Planner         ▢ planned   (planner agent itself: ✓ implemented)
Stage 2  Static graph + Judger sh.  ▢ planned
Stage 3  Builder (compile)          ▢ planned
Stage 4  General agent + sandbox    ▢ planned   (General template: ✓ implemented)
Stage 5  Budget guard               ▢ planned
Stage 6  Full loop                  ▢ planned
Stage 7  Multi-agent TUI            ▢ planned   (planner TUI: ✓ implemented)
```
