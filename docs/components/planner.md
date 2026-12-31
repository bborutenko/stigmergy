# Planner

> Path: **`src/planner/`** · Python 3.14 · deepagents (LangChain / LangGraph) ·
> OpenRouter · static-graph node `planner_builder` (role A)

**Status:** the Planner agent is **implemented** (`src/planner/agents.py`,
`src/planner/prompts.py`, `src/planner/tools.py`), including its **structured `Plan`
output**. The static graph persists the plan and its tasks to **SQLite** (`plans` and
`tasks` tables) through the `Store` protocol.

---

## What it does

The Planner receives the **goal** for a run and turns it into a complete, ordered
`Plan`. It is given the most freedom of any agent: it decides what the tasks are, how
many there are, how they are ordered, and what documents each one needs.

On a **re-run** (a loop from the Judger), the Planner also receives a `Verdict` listing
what failed, and must revise the plan accordingly.

It **only plans**. It may read files, fetch documents, and run read-only shell
inspection through `execute`, but it never modifies the project and never executes a
plan step. The read-only use of `execute` is enforced by the system prompt, not by the
tool layer.

---

## Inputs

| Input | Source | Notes |
|---|---|---|
| `goal` | the user | free-form natural language |
| `verdict` | the Judger | present only on a loop-back; lists discrepancies |
| environment documents | local files, web, SQLite | gathered through the tools below |

---

## Tools

The Planner sees this tool set: its filesystem tools come from a restricted
`FilesystemMiddleware(backend=..., tools=[...])` whose allowlist is
`PLANNER_FILESYSTEM_TOOLS` (`src/middlewares/filesystem.py`) — the six file tools `ls`, `read_file`,
`write_file`, `edit_file`, `glob`, `grep` plus `execute`. It omits `delete` only, so
`delete` is never reachable; `execute` is reachable and runs on the host by default
(working directory at the workspace root, environment scrubbed via `inherit_env=False`),
or via `docker exec` in a running container when `STIGMERGY_EXEC_BACKEND=docker` is set
(see the README section "Shell execution backends").
Each agent module calls `ensure_harness_profile()` (`src/harness.py`), which registers the
shared provider `HarnessProfile` (disables the general-purpose subagent `task`, excludes
no tools). The Builder and Judger instead use
`RESTRICTED_FILESYSTEM_TOOLS` (the six tools, no `execute`, no `delete`).

| Tool | Source | Purpose |
|---|---|---|
| `ls`, `read_file`, `glob`, `grep` | deepagents built-in | explore and read the project |
| `write_file`, `edit_file` | deepagents built-in | present but **not used** by the planning policy |
| `execute` | deepagents built-in (host shell by default, or `docker exec` in Docker mode) | read-only shell inspection; the prompt forbids modifying commands, but the tool itself is not restricted |
| `search` | `src/tools.py` (shared) | keyword search over local documents |
| `fetch_url` | `src/tools.py` (shared) | fetch a web page or raw remote file |
| `run_query` | `src/tools.py` (shared) | read-only SQL over an application/workspace SQLite DB (refuses the project store) |
| `ask_human` | `src/planner/tools.py` | pause the graph (`interrupt()`) to ask a clarifying question |

Tool **usage policy** (not a tool list) lives in the system prompt: `grep`/`search` for
content, `read_file` for files, `fetch_url` for external docs, `run_query` for structured
data, `execute` for read-only shell inspection only; plan only from materials actually
read; use `ask_human` sparingly.

`run_query` reads application/workspace SQLite files read-only; it refuses the project
store (`.stigmergy/stigmergy.db`, or the `DB_PATH` override) with
`ERROR: the stigmergy database is available only to the Judger.` The schema/path guide
`DATABASE_GUIDE` (`src/storage/description.py`) is not appended to the Planner system
prompt. The static graph, not the Planner, persists the structured `Plan` to SQLite.

---

## Output: the `Plan`

The Planner's output is **structured data**, not prose, and it is enforced by the agent's
`response_format` (`ToolStrategy(Plan)` in `src/planner/agents.py`). The schema lives in
`src/contracts/plans.py`; the full contract is in `contracts/interfaces.md` §2.

```jsonc
{
  "description": "What the project is, which problems it solves and why, the open questions, and the overall order of the work.",
  "tasks": [
    { "id": "1", "description": "Add a `GET /health` route returning {status: ok} and verify it with curl.",
      "relevant_files": ["docs/contracts/interfaces.md", "src/api/routes.py"],
      "tools": ["read_file", "edit_file"] },
    { "id": "2", "description": "Cover the new route with tests for 200 and 405.",
      "relevant_files": ["tests/"],
      "tools": ["read_file", "write_file", "grep"] }
  ],
  "sequence": ["1", "2"]
}
```

Three parts, in the Planner's own terms:

1. **description** — the general picture: what the project is, which problems it solves
   and why, which questions must still be answered, and the overall order of the work.
2. **tasks** — each task has an **id**, a **description** (what to do, how, how to
   verify), the **relevant files**, and the **tools** the executor should use.
3. **sequence** — the task ids in execution order, first to last. It is a list, so it
   cannot loop: every task id appears exactly once, and a repeated step must be a
   separate task. This is what the Builder turns into graph steps and edges.

The schema validator rejects a plan whose `sequence` duplicates, omits, or invents task
ids; `ToolStrategy` feeds that validation error back to the model so it can fix the plan.

---

## Persistence

Before the Builder runs, the static graph writes the `Plan` to the **SQLite** store
(`plans` table) and every `Task` from the plan to `tasks`, with its full description and
relevant documents, keyed by `run_id`, `attempt` and task `id`. The Judger later reads
exactly these rows — it validates against the *persisted* plan, not against anything the
Builder reports about it.

See `components/storage.md` for the schema.

---

## Prompt policy

The system prompt (`src/planner/prompts.py`) establishes:

- **Gather context before planning.** Use the tools; do not invent facts about files or
  data that were not inspected.
- **Structured output.** The final answer is the `Plan` object from `contracts/plans.py`; the
  prompt spells out each field (description, tasks, sequence) and what to put in it.
- **Atomic, verifiable tasks.** Each task is one clear action with a way to check it
  succeeded, and the executor can follow the sequence top to bottom.
- **Plan only.** Do not modify files or execute tasks. `execute` is for read-only
  inspection only: do not run shell commands that modify files or run builds/tests that
  change state. This restriction is prompt-enforced.
- **Prefer few tasks.** Keep the plan under ~15 tasks; a larger goal must be split.
- **Say so when underspecified.** If context reveals the task is contradictory, list the
  open questions in `description` instead of guessing.

Tools are passed via function calling with docstring descriptions; the prompt names them
only to state *policy*, not as an inventory to bind. A tool without a docstring crashes
the `@tool` decorator, so every tool keeps one.

---

## Boundaries

- The Planner does **not** execute the plan and does **not** build a graph. Its
  `execute` tool is available for read-only shell inspection by prompt policy, not by
  tool-level restriction.
- If the plan is wrong, the **Judger** sends it back; the Planner revises it.
- The Planner shares `planner_builder` with the Builder but is a distinct role with its
  own model call and its own output contract.

---

## Status: implemented vs. planned

**Implemented today**

- `planner_agent` built on `deepagents` with an explicit OpenRouter model
  (`init_chat_model(st.planner_model, api_key=st.API_KEY)`), `MemorySaver` checkpointer,
  `TodoListMiddleware`, and the restricted `FilesystemMiddleware` allowlist
  `PLANNER_FILESYSTEM_TOOLS` (six file tools plus `execute`, no `delete`; the shared
  provider `HarnessProfile` registered by `ensure_harness_profile()` in `src/harness.py`
  disables the general-purpose subagent and excludes no tools).
- Custom tools `search`, `fetch_url`, `run_query` (shared from `src/tools.py`; workspace
  SQLite only, the project store is refused) and the planner-only `ask_human`.
- Structured `Plan` output (`src/contracts/plans.py`) emitted through
  `ToolStrategy(Plan)`, with `sequence` validation.

**Implemented**

- SQLite persistence of tasks and plans (via the static graph's `PlanNode` and `Store`).

**Planned**

- Acceptance of a `Verdict` as input on loop-back.
- The Builder consuming the typed `Plan` object directly.

---

## Cross-references

- The frozen `Plan`/`Task` schema: [`contracts/interfaces.md`](../contracts/interfaces.md) §2.
- Where tasks are stored: [`storage.md`](./storage.md).
- What consumes the plan: [`builder.md`](./builder.md).
- Who checks it afterwards: [`judger.md`](./judger.md).
- Static-graph placement: [`ARCHITECTURE.md`](../ARCHITECTURE.md) §4.1.
