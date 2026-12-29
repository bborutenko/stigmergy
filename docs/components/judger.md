# Judger

> Path: **`src/judger/`** · static-graph node `judger`

**Status:** **implemented.** `src/judger/` has the `Verdict` schema
(`src/contracts/verdict.py`), a read-only `JudgerSession`, its four tools, the prompt
policy and the agent factory. The static graph runs it after the execute phase and
persists its `Verdict` to SQLite. It reads the `RunReport` and the plan and attempts'
artifacts from SQLite; no artifact directory is involved.

---

## What it does

The Judger is the **authority** on whether a run passed. It does not trust the Builder's
or a General agent's summary. It re-derives success from:

1. the **plan** the run was given, task by task;
2. the **`RunReport`** produced by the execute phase;
3. the **artifacts** recorded in SQLite for the attempt, checked against the **real
   project files**.

It then checks, task by task, whether the run actually met what the Planner asked for —
and emits a `Verdict` with the evidence for each task.

Because the Judger reads the plan itself, it validates against exactly what was planned,
even if the Builder or a General agent summarised it differently. That is why the tasks
are persisted before execution.

---

## The validation procedure

```text
read the plan the attempt was built from     # JudgerSession.plan, the persisted Plan
list and read the attempt's artifacts        # SQLite artifacts table, keyed (run_id, attempt)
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

The `RunReport` is produced by `run_graph` in the execute phase, persisted to
`run_reports`, and read alongside the persisted plan and attempt artifacts.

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

- **`passed = true`** → the static graph finalizes the run as `completed`, with the
  `RunReport` and verdict as the result.
- **`passed = false`** → the `Verdict` is kept as feedback and the static graph retries
  from its start phase while attempts remain; otherwise it finalizes the run as `failed`.

---

## Loop-back

A failing verdict routes from `judge` to the retry decision; while
`attempt < BUILD_MAX_ATTEMPTS`, the retry node increments the attempt and returns to the
graph's start phase (`plan` for `run`, `build` for `run_from_plan`). On that path:

- for a plan-start run, the Planner receives the `Verdict` alongside the original goal
  and **revises the plan** to address each discrepancy;
- the Builder re-compiles the revised plan;
- the execute phase re-runs the graph and the Judger re-validates.

The loop ends when the verdict passes or the attempt cap is reached; the run is then
finalized as `completed` only if the verdict passed, otherwise `failed`. Budget
enforcement is still **(planned)**.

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
| `list_artifacts` | SQLite `artifacts` for `(run_id, attempt)` | `{"ok": true, "files": [...]}` — artifact names, sorted |
| `read_artifact(name)` | SQLite `artifacts` for `(run_id, attempt)` | `{"ok", "name", "content", "truncated", "total_chars"}`; bare names only, 20000-char truncation |
| `check_coverage(verdict_json)` | `JudgerSession.coverage_errors` | every plan task judged exactly once, no unknown ids |

The agent also gets `search` and `run_query` from `src/tools.py`, and the deepagents
filesystem tools for reading the real project. `fetch_url` and `ask_human` are not part
of the Judger's tool set.

The Judger is the **only** agent that can query the project store. Its `run_query` tool
is `judger_run_query` (`src/tools.py`), exposed to the model under the same name
`run_query`; it opens `.stigmergy/stigmergy.db` (`DB_PATH` override) read-only. The
Planner and General agents get the shared `run_query`, which refuses that path and only
reads application/workspace SQLite files.

The canonical schema/path guide, `DATABASE_GUIDE` (`src/storage/description.py`), is
appended to the Judger system prompt only; update it whenever the schema changes. The
harness persists the Judger's `Verdict` to SQLite; the agent does not write to the
store.

Read-only is enforced by `JUDGER_SYSTEM_PROMPT`, not by removing `write_file` /
`edit_file`: the shared provider harness profile registered by `ensure_harness_profile()`
(`src/harness.py`) is keyed per provider and merged globally, excludes no tools, and
disables the general-purpose subagent; excluding tools there would remove them from every
other agent too.

---

## Status: implemented vs. planned

**Implemented today**

- `src/contracts/verdict.py` — `Verdict`, `TaskVerdict`, `Discrepancy`, and the
  consistency validators.
- `src/judger/session.py` — read-only `JudgerSession` (plan, artifact listing and
  reading, coverage check).
- `src/judger/tools.py`, `src/judger/prompts.py`, `src/judger/agents.py` — the four tools,
  the evidence/coverage policy, and `build_judger_agent` with `ToolStrategy(Verdict)`.
- `JUDGER_MODEL` and `st.judger_model` in `src/config/settings.py`.
- Static-graph `judge` node, `RunReport` input and `Verdict` persistence in the SQLite
  `verdicts` table (and mirrored as `verdict.json`).

**Planned**

- Budget enforcement during execution (the Judger loop is capped by
  `BUILD_MAX_ATTEMPTS`).

---

## Cross-references

- `Verdict` schema: [`contracts/interfaces.md`](../contracts/interfaces.md) §6.
- The tasks it validates: [`storage.md`](./storage.md), [`planner.md`](./planner.md).
- The report it reads: [`builder.md`](./builder.md).
- Static-graph placement and the loop: [`ARCHITECTURE.md`](../ARCHITECTURE.md) §4.2, §9.
