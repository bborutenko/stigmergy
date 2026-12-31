# Architecture: stigmergy (Target State)

**Document type:** Cross-cutting system design, agent responsibilities, the two-graph
model, and end-to-end data flow. This is the first read for a newcomer; for deep dives
into a single agent see `components/*.md`, and for the exact data contracts see
`contracts/interfaces.md`.

**Status:** The repository implements the **Planner** (`src/planner/`), its **terminal UI**
(`src/tui/`, `src/main.py`), the **General** template (`src/general/`), the shared
**contracts** (`src/contracts/`), the **workflow authoring library** (`src/workflow/`),
the **authoring sandbox** (`src/sandbox/`), the **compiler** and the **Builder's build
phase** (`src/builder/`), the **static graph** and **Judger** (`src/graph/`, `src/judger/`),
and the **SQLite store** (`src/storage/`). Dynamic-graph execution and budget enforcement
are marked **(planned)** throughout.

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
  is intended to be executed inside a **sandbox** (node isolation is still planned; today
  a General node's `execute` tool runs on the host by default, or via `docker exec` in a
  running container when the opt-in Docker execution backend is configured).

So the fixed graph is the *scaffold*, and the model-generated dynamic graph is the
*work*. The static graph guarantees the same five guarantees on every run:
plan → persist → build → execute → judge, with a loop back to the start when the
Judger is not satisfied.

There are exactly **four agent roles**:

| Agent | Lives in | Responsibility |
|---|---|---|
| **Planner** | static graph | Turn the goal into a structured plan: description, tasks, ordered sequence. Gather whatever documents the environment exposes. |
| **Builder** | static graph | Author `graph.py` against the workflow DSL, validate it through a five-rung ladder, and accept a `GraphManifest`. Execution and budget enforcement are planned. |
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
- **Bounded autonomy.** Every node declares exact step and token caps, and the run budget
  is their sum. (Enforcement is planned; only declaration and validation exist today.)
- **Isolation.** The Builder's authoring step runs in an isolated child process; General
  agents will run in a sandbox once dynamic-graph execution exists.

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
│               │  Plan → Builder → GraphManifest            │  compares to RunReport       │
│               │  GraphManifest → compiler → LangGraph      │                              │
│               │  budget declared per node (guard planned)  │                              │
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
                          executed inside the sandbox (planned)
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

1. has its model write a `graph.py` against the `workflow` authoring DSL — nodes,
   bounded routes, an entry point, per-node skills, output schemas and an exact
   `NodeBudget`;
2. executes that source in the **sandbox** to obtain a validated `GraphManifest`, with a
   five-rung ladder (`source`, `author`, `structure`, `compile`, `dry_run`) that spends
   no model tokens;
3. persists the source, manifest and check results as build artifacts.

Compiling the manifest into a LangGraph exists (`src/builder/compiler.py`), but executing
it with real agents and enforcing the budget are **(planned)**. There is no `RunReport`
yet.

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
Plan (ordered tasks)
   │
   ▼
Builder authors graph.py against the workflow DSL
   │
   ▼
sandbox authoring ──▶ GraphManifest { nodes, routes, per-node budgets, plan hash }
   │
   ▼
compiler ──▶ LangGraph (routing and retry bounds enforced)          [implemented]
   │
   ▼
run with one General agent per node ──▶ RunReport                   [planned]
   │                              │
   │                              └─ each node returns a NodeResult{next_node, ...}
   ▼
budget is declared per node and summed; enforcement is planned
```

Key properties:

- **Loops are allowed, and bounded.** A dynamic graph may loop when a test stage fails
  and the work must retry. The authored route carries `max_iterations` and an
  `on_exhausted` fallback, so the compiler cannot run a cycle forever. The loop is
  expressed in `graph.py`, not special-cased in the static graph.
- **One agent per node.** Every node is an instance of the **General** template with its
  own instructions, output schema and declared skills (`components/general-agent.md`).
- **Routing is the agent's decision.** A node returns `NodeResult.next_node`; it may only
  choose a target declared in its route. There are no routing predicates.
- **The report is the handoff (planned).** The dynamic graph's last node would produce the
  `RunReport` the Judger reads. No execution path exists yet.

---

## 6. Agent roster and boundaries

| Agent | Graph | Model-facing? | Writes | Reads | Owns |
|---|---|---|---|---|---|
| **Planner** | static | yes | — (the harness persists its `Plan`, tasks and `plan.json`) | environment (files, web, application SQLite via `run_query`, read-only shell via `execute`; the project store is refused) | the `Plan` |
| **Builder** | static | yes | via its tools: SQLite `graph_sources`, `check_results`, `graph_manifests`, `build_failures`, canonical artifacts | `Plan` | the authored source, the `GraphManifest`, the declared budget |
| **Judger** | static | yes | — (the harness persists its `Verdict`) | SQLite `tasks`, `RunReport`, project store via its Judger-only `run_query` | the `Verdict` |
| **General** | dynamic | yes | sandbox workspace (per-node); the harness persists its result in `RunReport.node_outputs` | node inputs; application SQLite via `run_query` (the project store is refused) | its node's output |

Boundaries that the design depends on:

- The **Planner never executes the plan**. It may read and run read-only shell
  inspection through `execute` (prompt-enforced, not tool-enforced), but it does not
  modify the project.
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
GraphManifest ─────── Builder ──▶ SQLite: graph_manifests, graph_sources, check_results
  │
  ▼
compiled LangGraph ──▶ execution ──▶ RunReport ──▶ SQLite: run_reports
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

- **SQLite is the stigmergic medium.** The harness leaves the traces (the Planner's
  `Plan` and tasks, the Builder's source/checks/manifest/failure, the `RunReport` with
  each node's structured result, and the `Verdict`); the Builder reads the plan and the
  Judger reads the persisted plan and report back. Agents do not write to the database.
  Nothing important is passed *only* in memory. This is what makes a run auditable and
  what makes the Judger independent of the Builder. (The project name — *stigmergy* —
  is the biological term for coordination through traces left in a shared environment;
  the SQLite store plays that role here.)
- **Only the Judger reads the project store.** Its `run_query` tool (internally
  `judger_run_query`, exposed under the same model-facing name `run_query`) opens
  `.stigmergy/stigmergy.db` read-only and is paired with `DATABASE_GUIDE` in its prompt.
  The shared `run_query` used by the Planner and General agents is for application and
  workspace SQLite files and refuses the project store path. Agents other than the
  Judger do not query stored run history.
- **The sandbox** isolates the Builder's authoring step today; the same boundary for
  dynamic-graph node execution is planned. A General node's `execute` tool and the
  Planner's read-only `execute` both run on the host by default and are not sandboxed.
  With `STIGMERGY_EXEC_BACKEND=docker` and a configured container/workdir, `execute`
  runs via `docker exec` in that running container while file tools stay on the host;
  startup checks fail closed. See `components/sandbox.md` and the README section
  "Shell execution backends".
- **The static graph runs outside the sandbox**; it orchestrates, it does not execute
  untrusted generated code.

---

## 9. Budget and failure model

**Budget.** Every node declares an exact `NodeBudget { max_steps, max_input_tokens,
max_output_tokens }`; `Workflow.build()` computes the run budget as the element-wise sum.
This **declaration and validation are implemented**. There is no runtime guard yet:
budget **enforcement** is **(planned)**.

**On breach (v1, planned).** When a guard exists, the dynamic graph aborts and the run
terminates with an error. There is **no automatic retry and no Judger verdict** in this
path — the run is marked `failed` with `reason = budget_exceeded`. This is the owner's
current decision ("the graph just stops and the work ends with an error"); smarter
handling (re-planning under a larger budget, or routing the breach to the Judger) is
explicitly deferred (`roadmap.md`, `ADR-4`, `ADR-10`).

**Other failures.**

| Failure | Behaviour |
|---|---|
| Planner cannot produce a valid `Plan` | Retry once inside the node; then terminal error. |
| Builder cannot author or validate `graph.py` | Terminal `BuildFailure` with the last rung's diagnostics. |
| A General node raises | The node records the error; the dynamic graph decides (it may loop, if the graph has a handler). |
| Judger finds discrepancies | Loop back to `planner_builder` with the `Verdict`. |
| Budget exceeded | Terminal error, no Judger (v1). |

---

## 10. Implemented vs. planned

| Area | Today | Target |
|---|---|---|
| Contracts | **implemented** (`src/contracts/`: `Plan`, `Task`, `NodeResult`, budget/manifest, diagnostics, `BuildFailure`) | unchanged |
| Planner | **implemented** (`src/planner/`), structured `Plan` included; plan persisted to SQLite by the static graph | unchanged |
| Planner tools | **implemented** (`src/tools.py` + `ask_human` in `src/planner/tools.py` + built-ins) | unchanged |
| TUI | **implemented** (`src/tui/app.py`, `src/tui/stream.py`, `src/main.py`) | add builder/judger/run views |
| Workflow DSL | **implemented** (`src/workflow/`: `Workflow`, `node`, `route`, `entry`, `build`, `validate_manifest`) | unchanged |
| Sandbox | **implemented for authoring** (`src/sandbox/`: isolated child, scrubbed env, CPU/time limits, network deny on macOS) | isolate node execution; container |
| Compiler | **implemented** (`src/builder/compiler.py`: manifest → LangGraph, routing and retry bounds) | unchanged |
| Builder | **implemented build phase** (`src/builder/`: session, seven tools, five-rung ladder, accept, SQLite writes) | budget enforcement |
| Static graph | **implemented** (`src/graph/static.py`: plan → build → execute → judge, retry, finalize) | budget enforcement |
| Judger | **implemented** (`src/judger/`: session, tools, verdict) | budget enforcement |
| General agent | **implemented** template (`src/general/`), structured `NodeResult` | enforced per-node skills + sandbox execution |
| Storage | **implemented** SQLite (`src/storage/`: `Store` protocol + `SQLiteStore`, artifacts as content BLOBs) | unchanged |
| Tests | **implemented** (`tests/`, `pytest.ini`; 159 passing) | grow with the run phase |

---

## 11. Where to go next

- Per-agent target deep dives: `docs/components/*.md`.
- Pictures instead of prose: `docs/diagrams/README.md` — call graphs from the entry point
  down, each box labelled with the class that owns it.
- Exact data contracts (Plan, Task, NodeResult, GraphManifest, diagnostics, BuildFailure): `docs/contracts/interfaces.md`.
- Why each decision was made: `docs/contracts/decisions.md`.
- Delivery order and deferrals: `docs/roadmap.md`.
- Vocabulary: `docs/CONCEPTS.md`.
