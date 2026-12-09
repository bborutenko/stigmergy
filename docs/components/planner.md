# Planner

> Path: **`src/planner/`** · Python 3.14 · deepagents (LangChain / LangGraph) ·
> OpenRouter · static-graph node `planner_builder` (role A)

**Status:** the Planner agent itself is **implemented** (`src/planner/agents.py`,
`src/planner/prompts.py`, `src/planner/tools.py`). The **structured `Plan` output** and
the **SQLite persistence** described below are **(planned)**.

---

## What it does

The Planner receives the **goal** for a run and turns it into a complete, ordered
`Plan`. It is given the most freedom of any agent: it decides what the tasks are, how
many there are, how they are ordered, and what documents each one needs.

On a **re-run** (a loop from the Judger), the Planner also receives a `Verdict` listing
what failed, and must revise the plan accordingly.

It **only plans**. It may read files and fetch documents, but it never modifies the
project and never executes a plan step.

---

## Inputs

| Input | Source | Notes |
|---|---|---|
| `goal` | the user | free-form natural language |
| `verdict` | the Judger | present only on a loop-back; lists discrepancies |
| environment documents | local files, web, SQLite | gathered through the tools below |

---

## Tools

The Planner sees this tool set (after `deepagents`'s built-ins are trimmed by the
`HarnessProfile` — `delete`, `execute` and the general-purpose subagent are excluded):

| Tool | Source | Purpose |
|---|---|---|
| `ls`, `read_file`, `glob`, `grep` | deepagents built-in | explore and read the project |
| `write_file`, `edit_file` | deepagents built-in | present but **not used** by the planning policy |
| `search` | `src/planner/tools.py` | keyword search over local documents |
| `fetch_url` | `src/planner/tools.py` | fetch a web page or raw remote file |
| `run_query` | `src/planner/tools.py` | read-only SQL over a local SQLite DB |
| `ask_human` | `src/planner/tools.py` | pause the graph (`interrupt()`) to ask a clarifying question |

Tool **usage policy** (not a tool list) lives in the system prompt: `grep`/`search` for
content, `read_file` for files, `fetch_url` for external docs, `run_query` for structured
data; plan only from materials actually read; use `ask_human` sparingly.

---

## Output: the `Plan`

The Planner's output is **structured data**, not prose. (Today it is prose in the
`GOAL / STEPS / NOTES` format; the structured form below is the target.) The full schema
is in `contracts/interfaces.md` §2.

```jsonc
{
  "overview": {
    "summary": "What must be done, in one or two sentences.",
    "relevant_files": ["src/api/routes.py", "tests/test_routes.py"],
    "context": "General context about the project that the executor needs."
  },
  "tasks": [
    { "id": "1", "description": "Add a `GET /health` route returning {status: ok}.",
      "relevant_docs": ["docs/contracts/interfaces.md", "src/api/routes.py"] },
    { "id": "2", "description": "Cover the new route with tests for 200 and 405.",
      "relevant_docs": ["tests/"] }
  ],
  "plan": [
    { "step": 1, "action": "task", "task_id": "1" },
    { "step": 2, "action": "task", "task_id": "2" },
    { "step": 3, "action": "verify", "description": "Run the tester over the new cases." }
  ]
}
```

Three parts, in the Planner's own terms:

1. **overview** — *what to do*, *which files are relevant*, and the *general project
   context*.
2. **tasks** — each task has an **id**, a **description**, and a list of **relevant
   documents**.
3. **plan** — the explicit order: "do task 1, then run the tester over these cases, …".
   This is what the Builder turns into graph steps and edges.

---

## Persistence

Before the Builder runs, every `Task` from the plan is written to the **SQLite** store
(`tasks` table) with its full description and relevant documents, keyed by `run_id` and
task `id`. The Judger later reads exactly these rows — it validates against the
*persisted* plan, not against anything the Builder reports about it.

See `components/storage.md` for the schema.

---

## Prompt policy

The system prompt (`src/planner/prompts.py`) establishes:

- **Gather context before planning.** Use the tools; do not invent facts about files or
  data that were not inspected.
- **Atomic, verifiable, ordered steps.** Each step is one clear action with a way to
  check it succeeded, and the executor can follow the list top to bottom.
- **Plan only.** Do not modify files, run destructive commands, or execute steps.
- **Prefer few steps.** Keep the plan under ~15 steps; a larger task must be split.
- **Say so when underspecified.** If context reveals the task is contradictory, list the
  open questions instead of guessing.

Tools are **not** listed in the prompt — they are passed via function calling with
docstring descriptions; the prompt defines *policy*, not inventory. A tool without a
docstring crashes the `@tool` decorator, so every tool keeps one.

---

## Boundaries

- The Planner does **not** execute and does **not** build a graph.
- If the plan is wrong, the **Judger** sends it back; the Planner revises it.
- The Planner shares `planner_builder` with the Builder but is a distinct role with its
  own model call and its own output contract.

---

## Status: implemented vs. planned

**Implemented today**

- `planner_agent` built on `deepagents` with an explicit OpenRouter model
  (`init_chat_model(st.planner_model, api_key=st.API_KEY)`), `MemorySaver` checkpointer,
  `TodoListMiddleware`, and the trimmed `HarnessProfile`.
- Custom tools `search`, `fetch_url`, `run_query`, `ask_human`.
- Prose `GOAL / STEPS / NOTES` output.

**Planned**

- Structured `Plan` output (overview / tasks / ordered steps) replacing the prose format.
- SQLite persistence of tasks and plans.
- Acceptance of a `Verdict` as input on loop-back.
- Emitting the `Plan` as a typed object the Builder consumes directly.

---

## Cross-references

- The frozen `Plan`/`Task` schema: [`contracts/interfaces.md`](../contracts/interfaces.md) §2.
- Where tasks are stored: [`storage.md`](./storage.md).
- What consumes the plan: [`builder.md`](./builder.md).
- Who checks it afterwards: [`judger.md`](./judger.md).
- Static-graph placement: [`ARCHITECTURE.md`](../ARCHITECTURE.md) §4.1.
