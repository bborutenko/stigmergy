# Concepts / Glossary — stigmergy

**Document type:** Project glossary for the **target state**. Defines every domain
term, abstraction, and non-obvious data shape used across the other docs
(`ARCHITECTURE.md`, `components/*.md`, `contracts/interfaces.md`). When a term is
unclear elsewhere, it is defined here and reused verbatim.

**Status:** Target. Only the Planner and the TUI exist in code today; everything else
is marked **(planned)** where it is introduced below.

---

## 1. The project

- **stigmergy** — the project name. In biology, *stigmergy* is coordination between
  agents through traces left in a shared environment (an ant colony's pheromone paths).
  Here the analogy is deliberate: the agents coordinate through **persistent artifacts**
  — the SQLite store and the run artifacts — rather than through direct, in-memory
  hand-offs. The name is an analogy, not a runtime feature: there is no pheromone
  bus and no message broker.
- **Hybrid multi-agent system** — the project's self-description. *Hybrid* because a
  fixed outer control flow (the static graph) contains a model-generated inner control
  flow (the dynamic graph). Not a free-form swarm: the outer shape is fixed.
- **Free-form goal** — the single natural-language task a user hands to the system at
  the start of a run. Everything else is derived from it.

---

## 2. The two graphs

- **Static graph** — the fixed outer LangGraph that every run executes. It is defined by
  the developer and never changes between runs. It contains two executable nodes,
  `planner_builder` and `judger`, plus the edge that loops a failed verdict back to the
  start. **(planned)**
- **Dynamic graph** — the inner LangGraph that the **Builder** generates per run from the
  Planner's plan. It is not known ahead of time: the model decides its nodes, edges and
  loops. It is executed inside the sandbox. **(planned)**
- **Node** — one step in a graph. In the static graph a node is a role bundle; in the
  dynamic graph a node is one **General agent** instance.
- **Edge / conditional edge** — a transition between nodes. A conditional edge is what
  expresses a **loop** in the dynamic graph (e.g. *test failed → go back to implement*).
- **Super-step** — one LangGraph execution round. The `max_steps` budget is counted in
  super-steps.

> **Three roles, two nodes.** The static graph has three *logical* roles (Planner,
> Builder, Judger) but two *executable* nodes: Planner and Builder are fused into
> `planner_builder` because they always run together and strictly in sequence. See
> `ADR-1`.

---

## 3. Agents

- **Planner** — the agent that turns the goal into a `Plan`. It may gather documents
  from everything the environment exposes (local files, web pages, SQLite). It never
  executes the plan. Exposed today as `planner_agent` in `src/planner/`. **(partially
  implemented: planning exists, structured persistence does not)**
- **Builder** — the agent that compiles the `Plan` into a `GraphSpec`, launches it in the
  sandbox, and enforces the budget. It owns the `GraphSpec` and the `RunReport`.
  **(planned)**
- **Judger** — the agent that validates the `RunReport` against the tasks stored in
  SQLite and emits a `Verdict`. It is the authority on whether a run passed. **(planned;
  `src/judger/` is an empty placeholder today)**
- **General agent** — the template for every execution worker in the dynamic graph. Each
  dynamic-graph node gets **its own instance** of the template with node-specific
  **skills**, tools and instructions. **General** is therefore both the *template* and
  the *family* of agents; a single run may contain many General instances. **(template
  implemented in `src/general/`; per-node skills and sandbox execution planned)**

---

## 4. Artifacts and data shapes

Field-level definitions live in `contracts/interfaces.md`; the shapes are listed here so
the vocabulary is complete.

- **Plan** — the Planner's structured output. Three parts: **description**, **tasks**,
  **sequence**. It is the contract between the Planner and the Builder, and later
  between the Planner and the Judger.
- **Description** — the first part of a `Plan`: what the project is, which problems it
  solves and why, the open questions, and the overall order of the work.
- **Task** — one unit of work in a `Plan`:
  `{ id, description, relevant_files, tools }`. Every task is persisted to SQLite before
  the Builder runs, and the Judger reads it back.
- **Sequence** — the third part of a `Plan`: the task ids in execution order ("task 1,
  then task 2, …"). It is a list, so it cannot loop; each task id appears exactly once.
  This is what the Builder translates into graph nodes and edges.
- **GraphSpec** — the Builder's declarative description of the dynamic graph: nodes,
  edges, conditional edges/loops, the per-node General-agent configuration, and the
  budget. It is a *specification*, not a compiled object; the Builder compiles it.
- **RunReport** — the dynamic graph's final report plus execution metrics (steps used,
  input/output tokens). Produced by the last node of the dynamic graph, consumed by the
  Judger.
- **Verdict** — the Judger's decision: `pass` or `fail`, with a structured list of
  discrepancies when it fails. A failing verdict is what loops the static graph back to
  `planner_builder`.
- **Budget** — the step and token ceiling: `max_steps`, `max_input_tokens`,
  `max_output_tokens`.
- **Budget guard** — the mechanism that estimates and enforces the budget. **(planned)**

---

## 5. Execution

- **Run** — one end-to-end attempt of the whole system on one goal: plan → build →
  execute → judge, including any loops. A run has an id and a status
  (`running` / `passed` / `failed` / `budget_exceeded`).
- **Sandbox** — the isolated environment where the dynamic graph and its General agents
  execute: own working directory, explicit tool allow-list, network policy, resource
  limits. **(planned)**
- **Skills** — the per-node capability set of a General agent (the tools it may call and
  the instructions/policies it follows). A General agent's skills are **dynamic**: they
  are chosen for the node, not fixed for the template. **(planned)**

---

## 6. Storage vocabulary

- **SQLite store** — the local database where plans, tasks, graph specs, run reports and
  verdicts are persisted. It is the **stigmergic medium**: the shared trace surface
  between the agents. **(planned)**
- **Artifact** — a file produced during a run (a generated graph, a log, a patch, a test
  report), stored under the run's artifact directory and referenced from SQLite.
- **Relevant docs** — the documents the Planner attaches to a task; they tell the
  Builder (and the General agent) what context the step needs.

---

## 7. Status vocabulary

Terms used to flag how real a described artifact is:

- **implemented** — present in `src/` today.
- **(planned)** — designed and documented here, not yet in code.
- **(deferred)** — intentionally postponed; see `roadmap.md`.
