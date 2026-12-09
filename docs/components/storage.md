# Storage

> Path: **`src/storage/`** *(planned)* · local SQLite store + run artifacts

**Status:** **(planned)**. No storage layer exists today. This file defines the target
schema and lifecycle.

---

## What it is

The **SQLite store** is the project's persistent, local record of every run. It is the
**stigmergic medium** — the shared trace surface through which the agents coordinate:

- the **Planner** writes the plan and its tasks;
- the **Builder** reads the plan's tasks indirectly (via the `Plan`) and writes the
  `GraphSpec` and the `RunReport`;
- the **Judger** reads the *persisted tasks* back and writes the `Verdict`.

Because the Judger reads the tasks from SQLite rather than from the Builder's summary,
the store makes the outcome verifiable and the validation independent.

SQLite is chosen because the project is single-host and educational: one file, no server,
fully inspectable. A future deployment could swap it for Postgres behind the same
accessor interface.

---

## Tables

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

graph_specs
  spec_id (PK) · run_id (FK) · attempt · spec_json · created_at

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
  run's history (plan₁ → spec₁ → report₁ → verdict₁ → plan₂ → …) is fully preserved.
- **Only the `GraphSpec` is stored**, not the compiled LangGraph object. The compiled graph
  is a build artifact rebuilt per attempt.
- **Statuses** for `runs.status`: `running`, `passed`, `failed`, `budget_exceeded`.

---

## Lifecycle

```text
run starts
  → insert runs(status=running)
Planner
  → insert plans(attempt=n), insert tasks[] (status=pending)
Builder
  → insert graph_specs(attempt=n)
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

## Artifact root

Run artifacts live under a deterministic root:

```text
<project>/.stigmergy/runs/<run_id>/
├── attempt_1/
│   ├── graph_spec.json
│   ├── nodes/<node_id>/log.txt
│   ├── report.json
│   └── artifacts/...        # files a node produced, test reports, diffs
└── attempt_2/...
```

The `artifacts` table stores paths relative to the run root so a run can be relocated.

---

## Why persist tasks before execution

This is the load-bearing decision of the whole design (`ADR-2`):

- the Judger must compare against **what was planned**, not against what the Builder
  claims;
- a run must be **auditable** after the fact — you can read the plan it was judged on;
- a **loop-back** needs the previous plan intact so the revised attempt can be diffed
  against it.

---

## Status: implemented vs. planned

**Implemented today:** nothing.

**Planned**

- `src/storage/` accessor with the tables above and a migration/bootstrap step.
- The `.stigmergy/runs/<run_id>/` artifact layout.
- Status transitions above.

---

## Cross-references

- Full SQL schema: [`contracts/interfaces.md`](../contracts/interfaces.md) §7.
- Producers/consumers: [`planner.md`](./planner.md), [`builder.md`](./builder.md),
  [`judger.md`](./judger.md).
- Persistence decision: [`contracts/decisions.md`](../contracts/decisions.md) `ADR-2`.
