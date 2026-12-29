# Builder

> Path: **`src/builder/`** · static-graph node `planner_builder` (role B)

**Status:** the **build phase is implemented** (`src/builder/`, `src/workflow/`,
`src/sandbox/`, `src/storage/`). It authors a `graph.py`, validates it through a
five-rung ladder and persists an accepted `GraphManifest`. **Executing** the compiled
graph (`run_graph`) and **enforcing** its budget are **(planned)**.

---

## What it does

The Builder turns the Planner's ordered `Plan` into a **`GraphManifest`** — a data-only
description of a dynamic LangGraph — and stops there. It is an agent whose tools are the
operations of one build attempt: it reads the plan, writes `graph.py`, runs checks,
repairs diagnostics and accepts the result.

The Builder does **not** run the plan's tasks, execute the dynamic graph, or edit the
project's source files.

---

## The build loop

`src/builder/session.py` owns one attempt. The model drives it through the seven tools in
`src/builder/tools.py`; every tool is a thin JSON wrapper that never raises into the agent
loop.

1. **`read_plan`** — the `Plan` as pretty JSON. Every node the model declares must claim
   one of its task ids.
2. **`write_graph(source)`** — stores the complete `graph.py`. The first write is the
   initial draft; every later write replaces it and spends one repair. After `accept`
   no write is allowed. Once `1 + BUILD_MAX_REPAIRS` writes have been made, a further
   write records a `repairs_exhausted` failure.
3. **`check_graph(rung)`** — runs the ladder up to the named rung and returns a
   `CheckResult`. Results are memoized on `(source sha256, rung)`, so checking an
   unchanged source again does not re-run the sandbox.
4. **`show_diagnostics(rung)`** — the last stored result for a rung, without re-running
   it. A rung that has not run returns `E_NOT_CHECKED`.
5. **`summarize_manifest`** — entry, nodes, routes and `uncovered_tasks` from the last
   compiled manifest.
6. **`accept_graph`** — allowed only when the current source has a passing `dry_run`
   check. Persists the source, the manifest and every check result, and returns a
   `graph_id`.
7. **`report_build_failure(reason)`** — records a `BuildFailure` with reason
   `repairs_exhausted`, `no_progress` or `not_accepted`.

The session also reports no progress on its own: `no_progress` is true when the last
three failing checks share the same rung and the same first diagnostic code.

---

## The verification ladder

`src/builder/checks.py` runs five rungs in order and stops at the first failure. None of
them spend a model token.

| Rung | What it checks | Where |
|---|---|---|
| `source` | size limit (100,000 chars), `ast.parse`, import allow-list, `build_workflow` defined | `check_source` |
| `author` | executes `graph.py` in the sandbox and returns the `GraphManifest` | `check_authoring` |
| `structure` | all structural rules from `workflow.validate_manifest` | `check_structure` |
| `compile` | builds the LangGraph; no node is invoked | `check_compile` |
| `dry_run` | invokes the compiled graph with deterministic scripted results | `check_dry_run` |

The source rung allows only these top-level modules:
`workflow`, `contracts`, `typing`, `dataclasses`, `collections`, `itertools`, `json`.

The dry run uses `FakeNodeFactory` with a script derived from the manifest's own routes:
each node walks to the first target that can still reach `END`. It proves the graph
compiles and routes inside its declared budget. It does **not** prove the plan's work was
done.

---

## The compiler

`src/builder/compiler.py` is the only place that knows LangGraph exists. It turns a
validated `GraphManifest` into a `CompiledStateGraph`:

- one graph node per manifest node, its agent supplied by a `NodeFactory`;
- a conditional edge per node that reads the `next_node` the node returned;
- a `RoutingError` when a node selects a target outside its route;
- a back-edge counter: a transition that closes a cycle is allowed only
  `max_iterations` times, after which the run continues at `on_exhausted`;
- a recursion limit set on the compiled graph (`with_config({"recursion_limit": ...})`),
  because this environment applies no default limit.

Back edges are classified by a depth-first walk from the entry: a target counts as a
back target for `src` only when it is still on the walk's stack. A forward edge into a
retry loop therefore does not consume the retry allowance.

### Node factories

| Factory | Use |
|---|---|
| `GeneralNodeFactory` | production: one General agent per node, built with the node's instructions and `output_schema` |
| `FakeNodeFactory` | deterministic: replays scripted results per node and records every call |

`GeneralNodeFactory` imports `general.agents` lazily, so importing the builder does not
require an API key.

---

## Persisted artifacts

`BuildSession` writes through the `Store` interface to `SQLiteStore`
(`src/storage/sqlite.py`). Everything is keyed by `(run_id, attempt)`:

- the plan and its tasks (`plans`, `tasks` rows);
- the authored source (`graph_sources` row);
- every check result (`check_results` rows);
- the accepted manifest (`graph_manifests` row);
- a failed attempt (`build_failures` row).

Each record also mirrors a canonical artifact into the `artifacts` table: `plan.json`,
`graph.py`, `checks.json`, `manifest.json` and, on failure, `build_failure.json`. Those
canonical names are reserved and rejected by `save_artifact`.

The `workspace` argument is an ephemeral scratch directory created by `BuildNode` with
`tempfile.TemporaryDirectory` for one build attempt and removed when the attempt ends. It
is not persisted. There is no `graph_specs` table and no `GraphSpec`; see
[`storage.md`](./storage.md) for the full schema and lifecycle.

---

## Settings

From `src/settings.py`:

- `BUILDER_MODEL` — required; the model that writes `graph.py`.
- `BUILD_MAX_REPAIRS` — default `5`; how many repairs one attempt may spend.
- `BUILD_MAX_ATTEMPTS` — default `3`; read but **not yet consumed**. It belongs to the
  planned static graph, not to a single `BuildSession`.
- `SANDBOX_TIMEOUT_S` — default `20.0`; wall-clock limit for one authoring pass.

---

## Boundaries

- The Builder **does not** decide what to do — only how the plan is expressed as a graph.
- The Builder **does not** execute the graph and does **not** validate success; the
  planned Judger owns that.
- The Builder **does not** return a `RunReport`. A failed attempt is a `BuildFailure`;
  the two are never mixed.

---

## Deferred

- `run_graph`: executing the compiled manifest with real General agents.
- Budget **enforcement** (only declaration and validation exist).
- The static graph that would consume `BUILD_MAX_ATTEMPTS`.
- The Judger's loop-back and the `Verdict` contract.
- Per-node skills enforced below the shared General envelope.
- TUI views for plans and builds.

---

## Cross-references

- Dynamic-graph contracts: [`contracts/interfaces.md`](../contracts/interfaces.md) §3.
- The library `graph.py` imports: [`contracts/interfaces.md`](../contracts/interfaces.md) §3.5.
- The plan it consumes: [`planner.md`](./planner.md).
- The agents it instantiates: [`general-agent.md`](./general-agent.md).
- Where authoring runs: [`sandbox.md`](./sandbox.md).
- Design decision: [`contracts/decisions.md`](../contracts/decisions.md) `ADR-10`.
