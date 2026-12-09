# Concepts / Glossary — stigmergy

**Document type:** Project glossary. Defines every domain term, abstraction, and
non-obvious data shape used across the other docs (`ARCHITECTURE.md`,
`components/*.md`, `contracts/interfaces.md`). When a term is unclear elsewhere, it is
defined here and reused verbatim.

**Status:** The Planner, its TUI, the General template, the contracts, the workflow
authoring library, the authoring sandbox, the compiler, the Builder's build phase and the
file artifact store exist in code. Everything else is marked **(planned)** where it is
introduced below.

---

## 1. The project

- **stigmergy** — the project name. In biology, *stigmergy* is coordination between
  agents through traces left in a shared environment (an ant colony's pheromone paths).
  Here the analogy is deliberate: the agents coordinate through **persistent artifacts**
  — the artifact store and, later, the SQLite store — rather than through direct,
  in-memory hand-offs. The name is an analogy, not a runtime feature: there is no
  pheromone bus and no message broker.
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
- **Dynamic graph** — the inner LangGraph that the **Builder** produces per run from the
  Planner's plan. It is not known ahead of time: the authored source decides its nodes,
  routes and bounded loops. Executing it is **(planned)**.
- **Node** — one step in a graph. In the static graph a node is a role bundle; in the
  dynamic graph a node is one **General agent** instance.
- **Route** — the single list of targets leaving a node. A node's final result names one
  of those targets as `next_node`; the compiler rejects a target outside the route. A
  route that closes a cycle carries `max_iterations` and an `on_exhausted` fallback, so
  no route can loop forever.
- **Super-step** — one LangGraph execution round. The run's `max_steps` (the sum of the
  node budgets) is used as the compiled graph's recursion limit; budget *enforcement* is
  **(planned)**.

> **Three roles, two nodes.** The static graph has three *logical* roles (Planner,
> Builder, Judger) but two *executable* nodes: Planner and Builder are fused into
> `planner_builder` because they always run together and strictly in sequence. See
> `ADR-1`.

---

## 3. Agents

- **Planner** — the agent that turns the goal into a `Plan`. It may gather documents
  from everything the environment exposes (local files, web pages, SQLite). It never
  executes the plan. Exposed today as `planner_agent` in `src/planner/`. **(implemented:
  structured planning; SQLite persistence is planned)**
- **Builder** — the agent that turns a `Plan` into a validated `GraphManifest`. Its model
  writes `graph.py` against the **authoring DSL**, the **sandbox** executes that source,
  and the **verification ladder** checks it until a dry run passes and the graph is
  accepted. It does not execute the graph or enforce a budget yet. **(build phase
  implemented; `run_graph` planned)**
- **Judger** — the agent that validates the `RunReport` against the tasks stored in
  SQLite and emits a `Verdict`. It is the authority on whether a run passed. **(planned;
  `src/judger/` is an empty placeholder today)**
- **General agent** — the template for every execution worker in the dynamic graph. Each
  dynamic-graph node gets **its own instance** of the template with node-specific
  instructions and an output schema. A node's **skills** are declared in the manifest,
  but every instance currently receives the same tool set. **(template implemented in
  `src/general/`; per-node skill restriction and sandboxed execution planned)**

---

## 4. Artifacts and data shapes

Field-level definitions live in `contracts/interfaces.md`; the shapes are listed here so
the vocabulary is complete.

- **Plan** — the Planner's structured output. Three parts: **description**, **tasks**,
  **sequence**. It is the contract between the Planner and the Builder, and later
  between the Planner and the Judger. **(implemented in `src/contracts/plans.py`)**
- **Description** — the first part of a `Plan`: what the project is, which problems it
  solves and why, the open questions, and the overall order of the work.
- **Task** — one unit of work in a `Plan`:
  `{ id, description, relevant_files, tools }`. Persisting tasks to SQLite before the
  Builder runs is **(planned)**.
- **Sequence** — the third part of a `Plan`: the task ids in execution order ("task 1,
  then task 2, …"). It is a list, so it cannot loop; each task id appears exactly once.
  The authored `graph.py` declares nodes that cover these tasks.
- **Authoring DSL** — the small library in `src/workflow/` that a generated `graph.py`
  imports: `Workflow(plan)`, `node(...)`, `route(...)`, `entry(...)` and `build()`, plus
  `END` and `validate_manifest`. It imports no framework and needs no API key.
- **`graph.py`** — the single source file the Builder's model writes. It defines
  `build_workflow(plan) -> Workflow`. It is executed by the sandbox, not imported into
  the parent process. **(implemented)**
- **GraphManifest** — the data-only result of running `graph.py`: `schema_version`,
  `compiler_version`, `plan_sha256`, `entry`, `nodes`, `routes` and a summed run
  `budget`. It is the only input to the trusted compile step. **(implemented)**
- **NodeManifest** — one node of a `GraphManifest`: `id`, `task_id`, `agent`, `skills`,
  `instructions`, `output_schema` (JSON Schema) and `budget`. **(implemented)**
- **RouteManifest** — one node's route: `src`, `targets`, `max_iterations`,
  `on_exhausted`. There are no routing predicates. **(implemented)**
- **NodeResult** — the structured answer every node returns: `summary`, `next_node`,
  `reason` and `problem` (required when returning to a node that already ran). Routing
  reads `next_node`. **(implemented)**
- **NodeBudget** — the exact per-node ceiling: `max_steps`, `max_input_tokens`,
  `max_output_tokens`, all required and at least 1. The run budget is their element-wise
  sum. **(implemented as declaration and validation; enforcement planned)**
- **Verification ladder** — the five checks a source passes before acceptance:
  `source`, `author`, `structure`, `compile`, `dry_run`. It spends no model tokens.
  **(implemented)**
- **BuildFailure** — the record of an attempt that stopped without an accepted graph:
  `reason`, `attempt`, `repairs`, `source_sha256`, `rung`, `codes`, `detail`.
  **(implemented)**
- **RunReport** — the dynamic graph's final report plus execution metrics (steps used,
  input/output tokens). It would be produced by the last node of the dynamic graph and
  consumed by the Judger. **(planned)**
- **Verdict** — the Judger's decision: `pass` or `fail`, with a structured list of
  discrepancies when it fails. A failing verdict is what loops the static graph back to
  `planner_builder`. **(planned)**
- **Budget guard** — the mechanism that enforces the declared budget during execution.
  **(planned)**

---

## 5. Execution

- **Run** — one end-to-end attempt of the whole system on one goal: plan → build →
  execute → judge, including any loops. A run would have an id and a status
  (`running` / `passed` / `failed` / `budget_exceeded`). **(planned)**
- **Build attempt** — one pass of the Builder from the first `write_graph` to acceptance
  or a `BuildFailure`. It is bounded by `BUILD_MAX_REPAIRS` and `SANDBOX_TIMEOUT_S`.
  **(implemented)**
- **Sandbox** — the isolated child process that runs one authoring attempt: `python -I`,
  a scrubbed environment with no API key, CPU and wall-clock limits, and network deny on
  macOS. Isolating dynamic-graph node execution is **(planned)**.
- **Skills** — the per-node capability set declared in a `NodeManifest`: a subset of the
  General envelope (`ls`, `read_file`, `write_file`, `edit_file`, `glob`, `grep`,
  `search`, `fetch_url`, `run_query`; no shell execution or recursive delete). They are
  declared and validated; **restricting an instance's actual tools is planned**.

---

## 6. Storage vocabulary

- **SQLite store** — the planned local database where plans, tasks, graph manifests, run
  reports and verdicts would be persisted. It is the intended **stigmergic medium**: the
  shared trace surface between the agents. **(planned)**
- **Artifact store** — the implemented file-based store in `src/storage/artifacts.py`. It
  writes one directory per attempt,
  `.stigmergy/runs/<run_id>/attempt_N/`, containing `plan.json`, `graph.py`,
  `checks.json`, `manifest.json` and, on failure, `build_failure.json`.
- **Artifact** — a file produced during a build or run (a generated graph, a check
  result, a log, a patch, a test report), stored under the run's artifact directory.
- **Relevant docs** — the documents the Planner attaches to a task; they tell the
  Builder (and the General agent) what context the step needs.

---

## 7. Status vocabulary

Terms used to flag how real a described artifact is:

- **implemented** — present in `src/` today.
- **(planned)** — designed and documented here, not yet in code.
- **(deferred)** — intentionally postponed; see `roadmap.md`.
