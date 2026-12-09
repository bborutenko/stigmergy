# Architecture: stigmergy (Target State)

**Document type:** Cross-cutting system design, agent responsibilities, the two-graph
model, and end-to-end data flow. This is the first read for a newcomer; for deep dives
into a single agent see `components/*.md`, and for the exact data contracts see
`contracts/interfaces.md`.

**Status:** Target architecture. The repository currently implements only the
**Planner** agent (`src/planner/`) and its **terminal UI** (`src/tui/`,
`src/main.py`); the **Builder**, **Judger** and **General** agents, the static
orchestrating graph, the dynamic-graph runtime, the sandbox and the SQLite store are
marked **(planned)** throughout. The glossary and the contracts are the authoritative
definitions of the target state.

**Language:** English.

---

## 1. Overview

**stigmergy** is an educational project that gives a planning AI agent **freedom of
action**: instead of a developer hard-coding what the system does, the agent decomposes
a free-form goal into a complete, ordered plan, and a second agent turns that plan into
an executable multi-agent graph.

The system is a **hybrid** of two graphs:

- a **static graph** — the fixed control flow that every run executes. It contains the
  **Planner** and **Builder** (one node, always sequential) and the **Judger** (the
  second node). Its shape never changes between runs.
- a **dynamic graph** — a LangGraph the **Builder** generates per run from the
  Planner's plan. It contains **General** agents as its nodes, may contain loops, and
  is executed inside a **sandbox**.

So the fixed graph is the *scaffold*, and the model-generated dynamic graph is the
*work*. The static graph guarantees the same five guarantees on every run:
plan → persist → build → execute → judge, with a loop back to the start when the
Judger is not satisfied.

There are exactly **four agent roles**:

| Agent | Lives in | Responsibility |
|---|---|---|
| **Planner** | static graph | Turn the goal into a structured plan: description, tasks, ordered sequence. Gather whatever documents the environment exposes. |
| **Builder** | static graph | Compile the plan into a dynamic LangGraph (`GraphSpec`), run it in the sandbox, and enforce a step/token budget. |
| **Judger** | static graph | Load the original tasks from SQLite, compare them with the dynamic graph's final report, and decide pass or loop-back. |
| **General** | dynamic graph | The execution worker, instantiated once per dynamic-graph node from a template, with per-node skills/tools. |

---

## 2. Design goals and non-goals

**Goals**

- **Agent-authored plans.** The decomposition of a goal is produced by the model, not
  by a developer. The Planner may gather documents from everything it can reach.
- **Agent-authored execution graphs.** The Builder turns the plan into a real LangGraph
  with nodes, edges, and loops — the agent decides the control flow, not the developer.
- **A fixed outer guarantee.** Planning, building, execution and judging always happen,
  in that order, on every run.
- **A verifiable outcome.** The Judger validates against the *persisted* plan, not
  against the Builder's own summary of it.
- **Bounded autonomy.** The Builder estimates steps and tokens up front and enforces a
  budget during execution.
- **Isolation.** General agents run in a sandbox; the dynamic graph cannot damage the
  host or leak secrets.

**Non-goals (v1)**

- No distributed execution. One run executes on one host.
- No self-modifying static graph. The outer graph is fixed by design.
- No automatic recovery from a budget breach. A breach is a terminal error (see §9).
- No multi-tenant isolation. The sandbox isolates the *process*, not multiple *users*.

---

## 3. The two graphs

```text
┌──────────────────────────── STATIC GRAPH (fixed, always runs) ───────────────────────────┐
│                                                                                           │
│   START ──▶ planner_builder ──────────────────────────────▶ judger ──(pass)──▶ END         │
│               │  Planner → Plan                            │                              │
│               │  Plan → SQLite                             │  loads tasks from SQLite     │
│               │  Plan → Builder → GraphSpec                │  compares to RunReport       │
│               │  GraphSpec → sandbox → RunReport           │                              │
│               │  budget guard on the whole execution       │                              │
│               │                                            │                              │
│               └◀──────────── (fail, with Verdict) ─────────┘                              │
│                                                                                           │
└───────────────────────────────────────────────────────────────────────────────────────────┘

                        the run above nests this DYNAMIC GRAPH (per run, agent-built)
                        ┌──────────────────────────────────────────────────────┐
   Plan.steps ─────────▶│ node_1 → node_2 → node_3 ⇄ (loop) → node_n → report   │
                        │   │        │         │                                │
                        │   General  General   General   ... one agent per node │
                        │   (skills/tools configured per node)                  │
                        └──────────────────────────────────────────────────────┘
                                     executed inside the sandbox
                                     under the step/token budget
```

**Why two graphs.** The static graph is what makes the system *predictable*: you always
know that a plan is produced, persisted, and later checked against the outcome. The
dynamic graph is what makes it *flexible*: the model can choose how many steps there
are, what each step does, and where the loops belong.

> **Node-count note (reconciling "three nodes" and "two nodes").** The static graph has
> **three logical roles** (Planner, Builder, Judger) but is built as **two executable
> nodes** — `planner_builder` and `judger` — because the Planner and Builder always run
> together, strictly in sequence, and hand off through one artifact (the `Plan`). This
> is recorded as `ADR-1` in `contracts/decisions.md`.

---

## 4. The static graph, node by node

### 4.1 `planner_builder` (node 1)

This node runs two roles back to back.

**Step A — Planner.** Given the goal (and, on a re-entry, the Judger's `Verdict`), the
Planner:

1. gathers context using its tools (`ls`, `read_file`, `glob`, `grep`, `search`,
   `fetch_url`, `run_query`, `ask_human`);
2. produces a structured `Plan` with three parts:
   - **description** — what the project is, which problems it solves and why, which
     questions remain open, and the overall order of the work;
   - **tasks** — a list of `{ id, description, relevant_files, tools }`;
   - **sequence** — the task ids in execution order (each exactly once, no loops) that
     the Builder will translate into graph steps.
3. persists every task, with its full description, to **SQLite** (`tasks` table).

The Planner output *is* the contract with the Builder and, later, the Judger. It is not
a prose answer; it is structured data (`contracts/interfaces.md` §2).

**Step B — Builder.** Given the `Plan`, the Builder:

1. compiles the ordered steps into a `GraphSpec` — a declarative description of a
   LangGraph (nodes, edges, conditional edges/loops, per-node agent configuration,
   budget);
2. launches that dynamic graph inside the **sandbox**;
3. runs the **budget guard** over the whole execution (steps and input/output tokens);
4. produces a `RunReport` — the dynamic graph's final report plus execution metrics.

A budget breach is terminal in v1: the dynamic graph is aborted, the run ends with an
error, and the `judger` node is not entered (§9).

### 4.2 `judger` (node 2)

Given the `RunReport` and the original tasks from SQLite, the Judger:

1. loads the tasks the Planner persisted (task ids, descriptions, relevant documents);
2. checks every task and every condition the Planner set — did all test cases pass, were
   all acceptance conditions met;
3. emits a `Verdict`:
   - **pass** → the run ends and the final report from the dynamic graph is the result;
   - **fail** → a structured list of errors/discrepancies, routed back to
     `planner_builder`, and the cycle repeats.

The Judger is the **authority**. It does not trust the Builder's summary; it re-derives
success from the persisted plan and the run report (`components/judger.md`).

---

## 5. The dynamic graph lifecycle

```text
Plan.plan (ordered steps)
   │
   ▼
Builder.compile() ──▶ GraphSpec { nodes, edges, loops, agent per node, budget }
   │
   ▼
Builder.estimate() ──▶ Budget (max_steps, max_input_tokens, max_output_tokens)
   │
   ▼
sandbox.run(GraphSpec) ──▶ node_1 → node_2 → … (loops allowed) ──▶ RunReport
   │                              │
   │                              └─ each node = one General agent instance
   │                                 (template + per-node skills/tools)
   ▼
budget guard watches every step and every token; on breach → abort (terminal)
```

Key properties:

- **Loops are allowed, and expected.** A dynamic graph may loop when, for example, a
  test stage fails and the work must retry. The Builder encodes the loop in the
  `GraphSpec`; it is not a special case in the static graph.
- **One agent per node.** Every node is an instance of the **General** template with its
  own skills, tools and instructions for that step (`components/general-agent.md`).
- **The report is the handoff.** The dynamic graph's last node produces the
  `RunReport`; it is what the Judger reads.

---

## 6. Agent roster and boundaries

| Agent | Graph | Model-facing? | Writes | Reads | Owns |
|---|---|---|---|---|---|
| **Planner** | static | yes | SQLite `tasks`, `plans`, artifacts | environment (files, web, SQLite via `run_query`) | the `Plan` |
| **Builder** | static | yes | SQLite `runs`, `graph_specs`, sandbox | `Plan` | the `GraphSpec`, the budget |
| **Judger** | static | yes | SQLite `verdicts` | SQLite `tasks`, `RunReport` | the `Verdict` |
| **General** | dynamic | yes | sandbox workspace (per-node) | node inputs, artifacts | its node's output |

Boundaries that the design depends on:

- The **Planner never executes**. It may read, but it does not modify the project.
- The **Builder never re-plans**. If the plan is wrong, the Judger loops back to the
  Planner; the Builder does not silently invent steps.
- The **Judger never executes**. It validates; it does not fix.
- The **General agent never plans the whole run**. It executes one node with the skills
  and tools it was given.

---

## 7. End-to-end data flow

For one run, the artifacts and their producers/consumers are:

```text
goal (user)
  │
  ▼
Plan ─────────────── Planner ──▶ SQLite: plans, tasks
  │
  ▼
GraphSpec ───────────── Builder ──▶ SQLite: graph_specs
  │
  ▼
sandbox execution ──▶ RunReport ──▶ SQLite: runs (+ artifacts)
  │
  ▼
Verdict ───────────── Judger ──▶ SQLite: verdicts
  │
  ├─(pass)─▶ END with RunReport
  └─(fail)─▶ back to Planner with Verdict.report (loop)
```

`contracts/interfaces.md` defines each artifact; `components/storage.md` defines the
tables and lifecycle.

---

## 8. Persistence, sandbox and isolation

- **SQLite is the stigmergic medium.** The Planner leaves traces (tasks); the Builder
  reads them; the Judger reads them back. Nothing important is passed *only* in memory.
  This is what makes a run auditable and what makes the Judger independent of the
  Builder. (The project name — *stigmergy* — is the biological term for coordination
  through traces left in a shared environment; the SQLite store plays that role here.)
- **The sandbox** isolates the dynamic graph: its own working directory, an explicit
  tool allow-list, network policy, and resource limits. See `components/sandbox.md`.
- **The static graph runs outside the sandbox**; it orchestrates, it does not execute
  untrusted generated code.

---

## 9. Budget and failure model

**Budget.** The Builder estimates the run before launch and enforces it during launch:

- `max_steps` — the number of dynamic-graph super-steps;
- `max_input_tokens` / `max_output_tokens` — cumulative model tokens.

**On breach (v1).** The budget guard aborts the dynamic graph and the run terminates
with an error. There is **no automatic retry and no Judger verdict** in this path — the
run is marked `failed` with `reason = budget_exceeded`. This is the owner's current
decision ("the graph just stops and the work ends with an error"); smarter handling
(re-planning under a larger budget, or routing the breach to the Judger) is explicitly
deferred (`roadmap.md`, `ADR-4`).

**Other failures.**

| Failure | Behaviour |
|---|---|
| Planner cannot produce a valid `Plan` | Retry once inside the node; then terminal error. |
| Builder cannot compile the `GraphSpec` | Terminal error with the compilation diagnostics. |
| A General node raises | The node records the error; the dynamic graph decides (it may loop, if the graph has a handler). |
| Judger finds discrepancies | Loop back to `planner_builder` with the `Verdict`. |
| Budget exceeded | Terminal error, no Judger (v1). |

---

## 10. Implemented vs. planned

| Area | Today | Target |
|---|---|---|
| Planner | **implemented** (`src/planner/`), structured `Plan` included | add SQLite persistence |
| Planner tools | **implemented** (`src/tools.py` + `ask_human` in `src/planner/tools.py` + built-ins) | unchanged |
| TUI | **implemented** (`src/tui/app.py`, `src/tui/stream.py`, `src/main.py`) | add builder/judger/run views |
| Static graph | — | **planned** (`planner_builder` → `judger`, loop) |
| Builder | — | **planned** (`GraphSpec` compile + run + budget) |
| Judger | placeholder package (`src/judger/`, empty) | **planned** (validation + verdict) |
| General agent | **implemented** template (`src/general/`) | per-node skills + sandbox execution |
| Sandbox | — | **planned** |
| SQLite store | — | **planned** |

---

## 11. Where to go next

- Per-agent target deep dives: `docs/components/*.md`.
- Exact data contracts (Plan, Task, GraphSpec, RunReport, Verdict): `docs/contracts/interfaces.md`.
- Why each decision was made: `docs/contracts/decisions.md`.
- Delivery order and deferrals: `docs/roadmap.md`.
- Vocabulary: `docs/CONCEPTS.md`.
