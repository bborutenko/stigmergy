# Judger

> Path: **`src/judger/`** *(placeholder today)* · static-graph node `judger`

**Status:** **(planned)**. `src/judger/` exists but is an empty placeholder package
(`agents.py`, `tools.py`, `prompts.py`, `__init__.py` — all empty). This file defines the
target design.

---

## What it does

The Judger is the **authority** on whether a run passed. It does not trust the Builder's
summary. It re-derives success from two sources:

1. the **original tasks** the Planner persisted to SQLite;
2. the **`RunReport`** the dynamic graph produced.

It then checks, task by task and condition by condition, whether the run actually met
what the Planner asked for — and emits a `Verdict`.

---

## The validation procedure

```text
load tasks(run_id) from SQLite          # the persisted plan, not the Builder's view
load RunReport(run_id)                  # what the dynamic graph claims + its metrics
for each task:
    check the task was attempted and its acceptance condition holds
check every global condition the Planner set (all cases passed, no open questions)
emit Verdict { passed, discrepancies[] }
```

Because it reads the tasks from **SQLite**, the Judger validates against exactly what was
planned, even if the Builder or a General agent summarised it differently. This is the
core reason tasks are persisted before execution.

---

## Output: the `Verdict`

Schema in `contracts/interfaces.md` §6.

```jsonc
{
  "passed": false,
  "discrepancies": [
    { "task_id": "2", "kind": "acceptance_failed",
      "detail": "Test case 'POST /health returns 405' failed: route accepts POST." },
    { "task_id": "1", "kind": "incomplete",
      "detail": "No evidence the health route was added to the router." }
  ],
  "summary": "1 task incomplete, 1 acceptance condition failed."
}
```

- **`passed = true`** → the static graph ends and the `RunReport` from the dynamic graph
  is the final result of the run.
- **`passed = false`** → the `Verdict` is routed back to `planner_builder` as input to
  the Planner, and the cycle repeats.

---

## Loop-back

The failing edge is `judger → planner_builder`. On that edge:

- the Planner receives the `Verdict` alongside the original goal, and must **revise the
  plan** to address each discrepancy;
- the Builder re-compiles and re-runs the revised plan;
- the Judger re-validates.

The loop repeats until the verdict passes or a **terminal** failure occurs (a budget
breach or a non-recoverable error — see `ARCHITECTURE.md` §9). There is no fixed retry
count on the Judger loop in v1; the budget guard is the runaway protection.

---

## Non-goals

- The Judger does **not** fix the work. It reports what is wrong.
- The Judger does **not** execute anything. It validates.
- The Judger does **not** re-plan. The Planner does, using the verdict.

---

## Tools

The Judger's tool set is **not designed yet**. The only certain access needs are read
paths; whether they are tools called by the model or plain functions around it is open.

| Need | Source |
|---|---|
| read persisted tasks | SQLite store (planned) |
| read the dynamic graph's `RunReport` | run result (planned) |
| inspect build artifacts (check results, test reports, diffs) | files under `.stigmergy/runs/<run_id>/attempt_N/` |

No tool is implemented. In particular, no `read_artifact` tool exists today, and none is
committed to here.

---

## Status: implemented vs. planned

**Implemented today:** nothing (empty placeholder).

**Planned**

- `src/judger/agents.py`, `prompts.py`, `tools.py` implementing the procedure above.
- The `Verdict` schema and its SQLite persistence.
- The `judger → planner_builder` failing edge in the static graph.

---

## Cross-references

- `Verdict` schema: [`contracts/interfaces.md`](../contracts/interfaces.md) §6.
- The tasks it validates: [`storage.md`](./storage.md), [`planner.md`](./planner.md).
- The report it reads: [`builder.md`](./builder.md).
- Static-graph placement and the loop: [`ARCHITECTURE.md`](../ARCHITECTURE.md) §4.2, §9.
