# Judger

> Path: **`src/judger/`** · static-graph node `judger`

**Status:** **partially implemented.** `src/judger/` now has the `Verdict` schema
(`src/contracts/verdict.py`), a read-only `JudgerSession`, its four tools, the prompt
policy and the agent factory. The static-graph wiring (`judger → planner_builder`) and
reading a `RunReport` are **(planned)** — there is no dynamic-graph execution yet, so the
judger today inspects the plan and the attempt artifacts on disk.

---

## What it does

The Judger is the **authority** on whether a run passed. It does not trust the Builder's
or a General agent's summary. It re-derives success from two sources:

1. the **plan** the run was given, task by task;
2. the **artifacts** the attempt left on disk, checked against the **real project files**.

It then checks, task by task, whether the run actually met what the Planner asked for —
and emits a `Verdict` with the evidence for each task. Once dynamic-graph execution
exists, the `RunReport` becomes a third source; it is not available today.

Because the Judger reads the plan itself, it validates against exactly what was planned,
even if the Builder or a General agent summarised it differently. That is why the tasks
are persisted before execution.

---

## The validation procedure

```text
read the plan the attempt was built from     # JudgerSession.plan, the persisted Plan
list and read the attempt's artifacts        # .stigmergy/runs/<run_id>/attempt_N/
for each task:
    read its description and relevant_files
    inspect the ACTUAL project files and the artifacts
    classify it done / incomplete / failed with evidence
check coverage with check_coverage(verdict_json)
emit Verdict { passed, summary, per_task, discrepancies }
```

The Judger validates against the `Plan` the run was given, not a summary the Builder or
a General agent wrote. Evidence for a task is what the Judger observed in the real files;
a claim inside an artifact is not evidence until it has been checked.

The `RunReport` that the dynamic graph will produce is not available yet. When
`run_graph` exists, the report becomes a second input alongside the attempt artifacts.

---

## Output: the `Verdict`

Schema in `docs/contracts/interfaces.md` §6 and `src/contracts/verdict.py`.

```jsonc
{
  "passed": false,
  "summary": "Task 1 is complete; task 2 fails its acceptance condition.",
  "per_task": [
    { "task_id": "1", "status": "done",
      "evidence": ["src/api/router.py:12 - health route registered"],
      "detail": "The route exists and is wired into the router." },
    { "task_id": "2", "status": "failed",
      "evidence": ["src/api/routes.py:40 - POST handler accepts the request"],
      "detail": "The stated acceptance condition required POST to return 405." }
  ],
  "discrepancies": [
    { "task_id": "2", "kind": "acceptance_failed",
      "detail": "Test case 'POST /health returns 405' failed: the route accepts POST." }
  ]
}
```

Validation is enforced by pydantic, so `ToolStrategy` rejects an inconsistent verdict and
the model corrects it:

- a `done` task must have non-empty `evidence`;
- `per_task` ids are unique;
- `passed` may be true only when every task is `done` and `discrepancies` is empty.

- **`passed = true`** → the static graph ends and the dynamic graph's result is the final
  result of the run.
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

`src/judger/tools.py` builds four tools bound to one `JudgerSession`, all returning JSON
strings:

| Tool | Source | Purpose |
|---|---|---|
| `read_plan` | `JudgerSession.plan` | the plan the attempt was built from |
| `list_artifacts` | `.stigmergy/runs/<run_id>/attempt_N/` | file names present in the attempt directory |
| `read_artifact(name)` | same directory | one artifact's content; bare names only, 20000-char truncation |
| `check_coverage(verdict_json)` | `JudgerSession.coverage_errors` | every plan task judged exactly once, no unknown ids |

The agent also gets `search` and `run_query` from `src/tools.py`, and the deepagents
filesystem tools for reading the real project. `fetch_url` and `ask_human` are not part
of the Judger's tool set.

Read-only is enforced by `JUDGER_SYSTEM_PROMPT`, not by removing `write_file` /
`edit_file`: the deepagents harness profile is registered per provider and merged
globally, so excluding them here would remove them from every other agent too.

---

## Status: implemented vs. planned

**Implemented today**

- `src/contracts/verdict.py` — `Verdict`, `TaskVerdict`, `Discrepancy`, and the
  consistency validators.
- `src/judger/session.py` — read-only `JudgerSession` (plan, artifact listing and
  reading, coverage check).
- `src/judger/tools.py`, `src/judger/prompts.py`, `src/judger/agents.py` — the four tools,
  the evidence/coverage policy, and `build_judger_agent` with `ToolStrategy(Verdict)`.
- `JUDGER_MODEL` and `st.judger_model` in `src/settings.py`.

**Planned**

- The `judger → planner_builder` failing edge in the static graph.
- `RunReport` as a second input once `run_graph` exists.
- Persisting the `Verdict` (SQLite / `verdicts` table).

---

## Cross-references

- `Verdict` schema: [`contracts/interfaces.md`](../contracts/interfaces.md) §6.
- The tasks it validates: [`storage.md`](./storage.md), [`planner.md`](./planner.md).
- The report it reads: [`builder.md`](./builder.md).
- Static-graph placement and the loop: [`ARCHITECTURE.md`](../ARCHITECTURE.md) §4.2, §9.
