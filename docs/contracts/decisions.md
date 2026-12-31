# Architectural Decision Record — stigmergy

This file is the ADR log. Each decision is recorded as **Context / Decision /
Consequences**. ADRs 1–9 describe the target architecture and were written before the
build phase existed; ADR-10 and ADR-11 record the design that was actually implemented
and supersede them where noted.

Numbering is `ADR-<n>` and follows the order in which the decisions shape the system.
Where a decision reconciles two statements in the original description, that is stated
explicitly.

> **Reference conventions.** Code is cited as `path/to/file.py:line`, relative to the repo
> root. Items not yet in code are marked `(planned)`. The current code implements the
> Planner, the General template, the shared contracts, the workflow authoring library, the
> authoring sandbox, the compiler and Builder, the static graph, the Judger, dynamic-graph
> execution, SQLite persistence and the MCP server. Budget enforcement is still planned.

---

## ADR-1: The static graph has three roles but two executable nodes

**Status:** Accepted **(planned)**.
**Driven by:** `ARCHITECTURE.md` §3–§4; `components/planner.md`, `components/builder.md`.

### Context
The intended flow names **three** agents on the fixed control path — Planner, Builder,
Judger — and states that all of them "must always execute" on every run. It also states
that the static graph has **two nodes**, one of which is "Planner + Builder" because they
"always work together and sequentially". These are not contradictory once the roles and
the executable nodes are separated.

### Decision
Model the static graph as **two executable nodes**:

- `planner_builder` — runs the **Planner** then the **Builder**, in strict sequence, inside
  one node; and
- `judger` — runs the **Judger**.

The three **logical roles** remain distinct: they have separate model calls, separate
prompts and separate output contracts. The static graph's **shape** is two nodes plus a
conditional edge `judger → planner_builder` for the failure loop.

### Consequences
- **Positive:** the fixed control flow is small and predictable; the Planner/Builder
  hand-off (the `Plan`) stays in one node; the loop target is unambiguous ("back to the
  first step").
- **Negative:** the Planner and the Builder cannot be routed independently in the static
  graph. If a future need arises to re-run only the Builder (e.g. a compile error with a
  still-valid plan), the node must be split — which is a deliberate, reversible change.
- **Neutral:** instrumentation still distinguishes planner time from builder time, so
  metrics are not lost by fusing them.

---

## ADR-2: Persist tasks to SQLite before the Builder runs; the Judger reads them back

**Status:** Accepted **(implemented)**.
**Driven by:** `components/storage.md`, `components/judger.md`, `contracts/interfaces.md` §7.

### Context
The Judger must check whether the run met **what the Planner asked for**, not whether the
Builder's own summary claims success. If validation read from in-memory state or from the
Builder's report, a dishonest or buggy Builder could pass itself.

### Decision
The Planner writes every `Task` (id, full description, relevant documents) to the
**SQLite** store before handing off to the Builder. The Judger loads those rows — keyed by
`run_id` — and validates the `RunReport` against them. The `RunReport` is the *claim*; the
persisted tasks are the *specification*.

### Consequences
- **Positive:** independent validation; a fully auditable run history; the loop-back can
  diff the revised plan against the previous attempt (`attempt` column).
- **Negative:** an extra write on the critical path and a schema to maintain.
- **Neutral:** only the `GraphSpec` is persisted, not the compiled graph; the compiled
  object is rebuilt per attempt.

---

## ADR-3: The Builder compiles a dynamic LangGraph; loops are first-class

**Status:** Superseded by ADR-10 for the input format. The Builder still compiles a
dynamic LangGraph with bounded loops, but it no longer consumes or persists a
`GraphSpec`: the model writes `graph.py` against the `workflow` DSL, and the compiled
artifact is a `GraphManifest`.
**Driven by:** `components/builder.md`, `contracts/interfaces.md` §3.

### Context
The project exists to give the model freedom in *execution structure*, not only in
planning. The plan includes verification steps ("run the tester over these cases"), and a
failed verification must be able to retry the work — i.e. the execution graph needs loops.

### Decision
The Builder translates the Planner's ordered steps into a **`GraphSpec`** — nodes, edges,
**conditional edges**, and a per-node General-agent configuration — and compiles it into a
real LangGraph executed in the sandbox. A verification step becomes a node with a
conditional edge whose failure path routes back to the implementation node. Loops are
expressed in the spec, not special-cased in the static graph.

### Consequences
- **Positive:** the model controls the execution topology; retry-on-failure is natural;
  the static graph stays tiny.
- **Negative:** a generated graph can be wrong or non-terminating — mitigated by the retry
  bound in the spec and the budget guard (ADR-4).
- **Neutral:** the same `GraphSpec` schema serves both the Builder and the sandbox.

---

## ADR-4: The budget guard aborts the graph terminally in v1

**Status:** Declaration superseded by ADR-10 (an exact `NodeBudget` is now required per
node); the terminal-abort enforcement is still **(planned)**. No budget guard runs yet.
**Driven by:** `components/builder.md` §"The budget guard", `ARCHITECTURE.md` §9,
`roadmap.md` §3.

### Context
A generated graph can consume unbounded steps and tokens, especially with loops. The
Builder must estimate step and token usage and enforce a ceiling. The original description
leaves open *what to do* on a breach, but specifies the v1 behaviour: "the graph just
stops and the work ends with an error."

### Decision
The Builder estimates `Budget { max_steps, max_input_tokens, max_output_tokens }` before
launch and enforces it during execution. **On breach (v1):** abort the dynamic graph,
mark the run `status = failed`, `reason = budget_exceeded`, and **do not enter the
Judger**. The run is terminal.

### Consequences
- **Positive:** a hard, simple safety net that cannot itself loop; predictable failure.
- **Negative:** a recoverable overrun is not recovered — the run must be retried by the
  user. Smarter handling (re-plan under a larger budget, or route the breach to the Judger
  for a structured failure) is **deferred**, and would be a new ADR when adopted.
- **Neutral:** the guard is layered on top of the sandbox's resource limits
  (ADR-7); token/step budget and CPU/memory/time limits are independent.

---

## ADR-5: The Judger is the gate; a failure loops back to the first node

**Status:** Accepted **(planned)**.
**Driven by:** `components/judger.md`, `ARCHITECTURE.md` §4.2, §9.

### Context
The run must not be declared done on the Builder's word. It must be checked against the
Planner's tasks and conditions, and a failed check must produce a new attempt rather than a
terminal failure.

### Decision
The Judger is the **authority** on success. It emits a `Verdict { passed, discrepancies }`.
`passed = true` ends the run with the dynamic graph's `RunReport` as the result.
`passed = false` feeds the verdict back into `planner_builder` (attempt += 1), where the
Planner must revise the plan to address each discrepancy. The loop repeats until pass or a
terminal failure (budget / non-recoverable error).

### Consequences
- **Positive:** the system converges by re-planning, not by the Builder guessing; every
  failed attempt leaves a recorded verdict and a preserved prior plan.
- **Negative:** the Judger loop has no fixed retry cap in v1; the budget guard is the
  runaway protection. A per-run attempt cap may be added later.
- **Neutral:** the Judger never fixes the work — it only reports; the Planner owns the fix.

---

## ADR-6: One General template, instantiated per node with dynamic skills

**Status:** Accepted; the template and per-node instantiation are **implemented** by
ADR-10. Per-node skill *restriction* is declared in the manifest but not yet enforced:
every instance currently receives the same full default tool set, including `execute`
and `delete`.
**Driven by:** `components/general-agent.md`, `contracts/interfaces.md` §3.

### Context
The dynamic graph's nodes do different kinds of work (write code, run tests, research,
review). Making each kind a separate agent class would multiply contracts and diverge
permissions. The original description calls for "dynamic change" of a General agent's
skills so that "for each node a general agent is created from the template."

### Decision
Define **one General template** — base instructions, a tool-permission envelope, and a
node state/result contract — and instantiate it **once per dynamic-graph node**. Each
node's `GraphSpec` entry selects that instance's **skills** (a subset of the envelope) and
instructions. Variants such as *implement / tester / research / review* are skill
selections of the same template, not separate classes.

### Consequences
- **Positive:** node capability is data, chosen by the plan, not code; one place to audit
  permissions; any node can be wired to any node.
- **Negative:** capability bugs are configuration bugs (a node granted too much); the
  envelope and the per-node subset must both be enforced.
- **Neutral:** the template is where future per-node "skill growth" hooks attach.

---

## ADR-7: The dynamic graph runs in an isolated sandbox

**Status:** Partially implemented by ADR-10: an isolation boundary exists for the
Builder's *authoring* step only. Isolation for dynamic-graph node execution is
**(planned)**. Current deviation: a General node's `execute` tool runs on the host via
`LocalShellBackend` by default and is not sandboxed (with `STIGMERGY_EXEC_BACKEND=docker`
it runs via `docker exec` in a running container while file tools stay on the host; see
the README section "Shell execution backends"); this is temporary, and container-grade
node isolation is still required.
**Driven by:** `components/sandbox.md`, `ARCHITECTURE.md` §8.

### Context
The dynamic graph is generated at runtime and executed. Its nodes run model-directed
actions, potentially including file writes and shell commands. The host must not be exposed
to a generated graph's mistakes.

### Decision
Execute the dynamic graph inside a **sandbox** with, at minimum: a per-run working
directory, an explicit per-node tool allow-list, default-deny network with an allow-list,
process isolation from the static graph, resource limits, and least-privilege secrets. The
static graph orchestrates outside the sandbox. Tear-down is unconditional.

### Consequences
- **Positive:** a generated graph can fail, loop or misbehave without taking down the
  orchestrator or damaging the host; the blast radius is bounded by construction.
- **Negative:** sandbox setup cost per run; some tools (network, package install) require
  explicit policy.
- **Neutral:** the isolation *mechanism* (subprocess/OS sandbox vs. container) is left open;
  the dimensions above are the requirement. Multi-tenant isolation is **out of scope**.

---

## ADR-8: The Planner reads the environment but does not execute the plan

**Status:** Accepted; the planner agent is **implemented**. The Planner now has the
`execute` tool (host shell by default, or `docker exec` when `STIGMERGY_EXEC_BACKEND=docker`)
and may run read-only inspection commands; the read-only
constraint is enforced by prompt policy, not by the tool layer.
**Driven by:** `components/planner.md`, `src/planner/prompts.py`.

### Context
The Planner is given broad tools — it "can gather all documents from the environment
available to it." But if it could also modify or run the plan's steps, planning and
execution would blur and the Judger's job (validate a separate executor's work) would
lose meaning.

### Decision
The Planner may **read** (built-in file tools, `execute` for read-only shell inspection,
`search`, `fetch_url`, and `run_query` for application/workspace SQLite files; the project
store is refused and only the Judger may read it) and may **ask a human** (`ask_human` /
interrupt), but it must not modify files or execute plan steps.
The Planner's restricted `FilesystemMiddleware` allowlist is
`PLANNER_FILESYSTEM_TOOLS` (`src/middlewares/filesystem.py`): the six file tools plus `execute`,
still omitting `delete`. `execute` runs on the host by default (cwd at the workspace
root, `inherit_env=False` scrubs the environment), or via `docker exec` in a running
container when `STIGMERGY_EXEC_BACKEND=docker` is set; `virtual_mode` restricts only the
filesystem tools, not the shell. Each agent module calls `ensure_harness_profile()` from
`src/harness.py`, registering the shared provider `HarnessProfile` (disables the
general-purpose subagent `task`, excludes no tools). The system prompt
states "You only PLAN" and restricts `execute` to read-only inspection. The Builder and
Judger use `RESTRICTED_FILESYSTEM_TOOLS` (the six file tools, omitting both `delete` and
`execute`).

### Consequences
- **Positive:** clean separation between planning and execution; the plan is a contract,
  not a side effect. The Planner can inspect the environment with shell commands when
  file tools are not enough.
- **Negative:** the read-only use of `execute` is prompt-enforced, not tool-enforced; a
  misbehaving Planner can run commands that modify files. The Planner may still need a
  fact that only executing a step could produce; it must plan around that or ask the
  human.
- **Neutral:** `write_file`/`edit_file` remain in the tool set but are not used by policy;
  tightening both this and `execute` to a hard exclusion is possible later.

---

## ADR-9: SQLite is the local coordination medium

**Status:** Accepted **(implemented)**; the per-run artifact directory mentioned below was
replaced by SQLite artifact storage in ADR-11.
**Driven by:** `components/storage.md`, `CONCEPTS.md` §1/§6.

### Context
The agents need a shared, durable surface to hand off plans, tasks, specs, reports and
verdicts, and the Judger needs to read the plan independently. The project is educational
and single-host.

### Decision
Use a local **SQLite** database as the sole persistent store, including artifact content.
It plays the role the project's name evokes — the shared environment in which agents leave
and read traces. The harness persists each agent's structured result (the Builder writes
through its tools); agents do not write to the database. Only the Judger may read the
project store through its `run_query`; other agents' shared `run_query` is limited to
application/workspace SQLite files. The accessor is an interface so a server database can
replace SQLite later without changing the agents.

### Consequences
- **Positive:** one inspectable file, no server, trivial local reproducibility; runs are
  auditable after the fact.
- **Negative:** not suitable for concurrent multi-host execution; write concurrency is
  limited.
- **Neutral:** the name "stigmergy" is an analogy for coordination-through-traces; there
  is no message broker or pheromone bus.

---

## ADR-10: The Builder authors Python against a workflow DSL; only trusted code compiles the manifest

**Status:** Implemented for the authoring/build phase (`src/contracts/`, `src/workflow/`,
`src/sandbox/`, `src/builder/`, `src/storage/`). Dynamic-graph execution, the static
graph and the Judger are now implemented; budget enforcement remains **(planned)**.
Artifact persistence was replaced by SQLite in ADR-11. Supersedes the `GraphSpec` form of
ADR-3 and the budget declaration in ADR-4.
**Driven by:** `components/builder.md`, `components/sandbox.md`,
`components/general-agent.md`, `contracts/interfaces.md` §3.

### Context
The earlier design had the model emit a declarative `GraphSpec` (nodes, edges, a named
routing predicate). That makes the model responsible for a schema it cannot test, and it
leaves loop safety and node output shape implicit. The build phase that was implemented
instead has the model write ordinary Python against a small authoring library, and runs
that file in an isolated child process to obtain a validated data manifest. Only trusted
code turns the manifest into a LangGraph.

### Decision

1. **Authored source, then data, then graph.** The Builder's model writes `graph.py`
   against `src/workflow/`: `Workflow(plan)`, `node(...)`, `route(...)`, `entry(...)`,
   `build()`. The sandbox executes it via `workflow/launcher.py` and returns a
   `GraphManifest` (pure data). `builder/compiler.py` is the only code that constructs a
   LangGraph. The model never builds a `StateGraph` and never runs the dynamic graph.
2. **The agent chooses the route; there are no predicates.** Each node returns a
   `NodeResult` whose `next_node` is the routing decision. A node may only choose a
   target declared in its `RouteManifest.targets`; the compiler enforces this at run time
   (`RoutingError`). Back-edges are bounded by `RouteManifest.max_iterations` with an
   `on_exhausted` fallback, and `problem` is required when returning to a node that
   already ran. The predicate registry is gone.
3. **Per-node output schemas.** A builder may declare a `NodeResult` subclass with extra
   fields as a node's `output_schema`. The manifest stores its JSON Schema, and the
   General instance is built with `ToolStrategy(<schema>)`, so the structured result is a
   tool call rather than prose.
4. **Exact per-node budgets, summed into a run budget.** Every node declares a
   `NodeBudget(max_steps, max_input_tokens, max_output_tokens)`, all required and at
   least 1. `Workflow.build()` computes the run budget as the element-wise sum.
   Enforcement is deferred: only declaration and validation exist today.
5. **A five-rung verification ladder costs no model tokens.** `builder/checks.py` runs
   `source` (parse, imports, entrypoint), `author` (execute in the sandbox), `structure`
   (validate the manifest), `compile` (build the LangGraph) and `dry_run` (execute it
   with `FakeNodeFactory`). The dry run never uses a real provider; a passing dry run
   proves the graph compiles and routes inside its declared budget, not that the plan's
   work was done.
6. **Isolation is hygiene, not a security boundary (on macOS).** The authoring child runs
   under `python -I`, a scrubbed environment with no API key, a per-attempt working
   directory, `RLIMIT_CPU`, a wall-clock timeout with process-group kill, and a
   `sandbox-exec` deny-network profile when available. `RLIMIT_AS` cannot be lowered on
   macOS, so there is no memory limit. A container is the documented next step before
   shell execution, package installation or multi-user use. Current deviation: the
   General agent's `execute` tool (and the Planner's read-only `execute`) is granted and
   runs on the host via `LocalShellBackend` without a sandbox by default; with
   `STIGMERGY_EXEC_BACKEND=docker` it runs via `docker exec` in a running container
   (file tools stay on the host, startup checks fail closed). A container-grade sandbox
   for node execution is still planned.
7. **Build failures are observations, not reports.** A failed attempt is persisted as a
   `BuildFailure` (reason, attempt, repairs, source hash, last rung, codes, detail). It is
   never synthesised into a `RunReport`; there is no run yet.

### Consequences
- **Positive:** the model writes a language it can reason about and the system validates
  it in layers; routing safety and loop bounds are structural rather than prompt-only;
  every check up to and including the dry run is deterministic and offline; the artifact
  of a build is inspectable JSON plus the source that produced it.
- **Negative:** the authoring library is a public surface that must stay small and
  stable; the model can still write a graph that is structurally valid but semantically
  wrong, which only execution and the Judger can catch.
- **Neutral:** `BUILD_MAX_ATTEMPTS` was subsequently consumed by the static graph, and
  the file-based `ArtifactStore` was replaced by SQLite (both in ADR-11).

### Deferred
Budget enforcement and per-node skill restriction below the shared envelope.

---

## ADR-11: SQLite is the sole store; artifacts live in the database

**Status:** Accepted **(implemented)**. Supersedes the per-run artifact directory of
ADR-9 and the file-based `ArtifactStore` placeholder of ADR-10.
**Driven by:** `components/storage.md`, `contracts/interfaces.md` §4/§7,
`src/storage/sqlite.py`.

### Context
The interim implementation wrote attempt artifacts as files under
`.stigmergy/runs/<run_id>/attempt_<n>/` through `ArtifactStore`, while plans, tasks,
reports and verdicts were designed for SQLite. That split the run's state across a
directory tree and a database, exposed an `artifacts_dir` on `RunResult`, and left the
Judger reading artifacts from disk rather than from the same store as the plan. The
file store was explicitly a stand-in for the SQLite store.

### Decision
1. **One store.** `SQLiteStore` implements the `Store` protocol and persists runs,
   attempts, plans, tasks, graph sources, check results, graph manifests, build
   failures, run reports, verdicts and artifacts. The file-based `ArtifactStore` is
   removed.
2. **Artifact content in SQLite.** Artifacts are rows in `artifacts` keyed by
   `(run_id, attempt, name)`, with `content BLOB`, `sha256`, `size_bytes`, `kind` and
   `media_type`. JSON records are mirrored as canonical artifacts (`plan.json`,
   `graph.py`, `checks.json`, `manifest.json`, `build_failure.json`, `report.json`,
   `verdict.json`); `save_artifact` rejects those reserved names.
3. **One database file.** `DB_PATH` (default `.stigmergy/stigmergy.db`), resolved by
   `workspace.db_path()` relative to `workspace_root()`. `PRAGMA user_version` carries
   `SCHEMA_VERSION = 1`; foreign keys are enabled with cascading deletes; file
   databases use WAL, a busy timeout and a lock around the single connection.
4. **No materialized per-run directory.** The Builder's workspace is an ephemeral
   temporary directory created for one build attempt and removed when it ends. The
   run does not create `.stigmergy/runs/`. Legacy files there are neither imported nor
   deleted.
5. **Names, not paths, at the boundary.** `RunResult.artifacts` is a list of artifact
   names from the last attempt; `artifacts_dir` does not exist. The Judger lists and
   reads artifacts from SQLite (`{"ok", "files"}` for the listing; 20,000-character
   read truncation).

### Consequences
- **Positive:** one transactional source of truth keyed by `(run_id, attempt)`; the
  Judger reads the persisted plan and artifacts from the same store; no stale run
  directories to clean up; runs remain reproducible and inspectable in one file.
- **Negative:** large artifacts grow the database; inspecting them requires SQL or
  the store API rather than opening a file; lost database means lost run history.
- **Neutral:** the `Store` protocol remains the seam for a future non-SQLite backend.
  Existing `.stigmergy/runs/` directories are ignored and left untouched.
