# Storage

> Path: **`src/storage/`** · file artifact store now, SQLite store planned

**Status:** the **file-based artifact store is implemented** (`src/storage/artifacts.py`).
The SQLite schema and lifecycle below are **(planned)**; no database exists yet.

---

## What exists today: the artifact store

`ArtifactStore` writes one build attempt's artifacts under a deterministic path:

```text
.stigmergy/runs/<run_id>/attempt_<n>/
  plan.json            # the Plan the attempt was built from
  graph.py             # the authored source
  checks.json          # every CheckResult, in order
  manifest.json        # the accepted GraphManifest
  build_failure.json   # present only when the attempt failed
  workspace/           # the sandbox working directory for the attempt
```

- The same run, attempt and artifact always land on the same path, so an attempt can be
  replayed and its files inspected by hand.
- Pydantic models are written with `model_dump_json(indent=2)`; `checks.json` is a JSON
  array of `CheckResult` objects. Everything is UTF-8.
- `run_id` is one path component. A separator, `.`/`..` or NUL is rejected.
- `graph.py` is written on every `write_graph`, including repairs. `plan.json` is written
  on the first write. `build_failure.json` is written only by a failed attempt.

This layer is a stand-in for the planned SQLite store. `ArtifactStore` is the seam that
would be replaced; callers depend on it, not on the directory layout.

---

## Planned: the SQLite store

The **SQLite store** would be the project's persistent, local record of every run: the
**stigmergic medium** — the shared trace surface through which the agents coordinate.

- the **Planner** writes the plan and its tasks;
- the **Builder** reads the plan and writes the graph manifest and build artifacts;
- the **Judger** reads the *persisted tasks* back and writes the `Verdict`.

Because the Judger would read tasks from SQLite rather than from the Builder's summary,
the store would make the outcome verifiable and the validation independent.

SQLite is chosen because the project is single-host and educational: one file, no server,
fully inspectable. A future deployment could swap it for Postgres behind the same
accessor interface.

### Tables

The field-level schema (types, nullability) is in `contracts/interfaces.md` §7. The
logical shape:

```text
runs
  run_id (PK) · goal · status · reason · created_at · finished_at

plans
  plan_id (PK) · run_id (FK) · attempt · description_json · sequence_json · created_at

tasks
  task_id (PK) · run_id (FK) · plan_id (FK) · task_key · description
  relevant_files_json · tools_json · status · created_at
  -- one row per task, persisted BEFORE the Builder runs; read by the Judger

graph_manifests
  manifest_id (PK) · run_id (FK) · attempt · manifest_json · created_at

runs_report
  report_id (PK) · run_id (FK) · report_json · steps_used
  input_tokens_used · output_tokens_used · created_at

verdicts
  verdict_id (PK) · run_id (FK) · attempt · passed · discrepancies_json
  summary · created_at

artifacts
  artifact_id (PK) · run_id (FK) · path · kind · created_at
```

Notes:

- **`tasks.task_key`** is the task `id` from the `Plan` (string, e.g. `"1"`), unique per
  run — not a global integer.
- **`attempt`** increments each time the static graph loops back to `planner_builder`, so a
  run's history (plan₁ → manifest₁ → report₁ → verdict₁ → plan₂ → …) is fully preserved.
- **Only the `GraphManifest` is stored**, not the compiled LangGraph object. The compiled
  graph is a build artifact rebuilt per attempt.
- **Statuses** for `runs.status`: `running`, `passed`, `failed`, `budget_exceeded`.

### Lifecycle (planned)

```text
run starts
  → insert runs(status=running)
Planner
  → insert plans(attempt=n), insert tasks[] (status=pending)
Builder
  → insert graph_manifests(attempt=n)
sandbox run
  → insert runs_report, insert artifacts[]
Judger
  → update tasks.status, insert verdicts(attempt=n)
  → pass:  update runs(status=passed, finished_at)
  → fail:  insert nothing terminal; loop back, attempt=n+1
budget breach
  → update runs(status=budget_exceeded, reason=budget_exceeded, finished_at)
  → no verdict row (ADR-4)
```

---

## Why persist tasks before execution

This is the load-bearing decision of the target design (`ADR-2`):

- the Judger must compare against **what was planned**, not against what the Builder
  claims;
- a run must be **auditable** after the fact — you can read the plan it was judged on;
- a **loop-back** needs the previous plan intact so the revised attempt can be diffed
  against it.

None of this is wired yet: the Planner does not persist tasks and there is no Judger.

---

## Status: implemented vs. planned

**Implemented today**

- `ArtifactStore` in `src/storage/artifacts.py`, with the attempt layout above.
- Deterministic file names and `run_id` path validation.

**Planned**

- A SQLite accessor with the tables above and a migration/bootstrap step.
- Status transitions above and the Judger's read-back path.
- Replacing the file store behind the same seam.

---

## Cross-references

- Full SQL schema: [`contracts/interfaces.md`](../contracts/interfaces.md) §7.
- Producers/consumers: [`planner.md`](./planner.md), [`builder.md`](./builder.md),
  [`judger.md`](./judger.md).
- Build artifacts: [`builder.md`](./builder.md) §"Persisted artifacts".
- Persistence decision: [`contracts/decisions.md`](../contracts/decisions.md) `ADR-2`,
  `ADR-10`.
