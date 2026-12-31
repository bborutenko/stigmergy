# General agent

> Path: **`src/general/`** · runs inside the dynamic graph · one instance per node

**Status:** the **template is implemented** (`src/general/agents.py`, `prompts.py`):
a default `general` instance plus `build_general_agent(*, instructions, output_schema)`
for per-node instances, returning a structured `NodeResult` (or a node-specific
subclass). Per-node **skill restriction** is **(planned)**; skills are declared in the
manifest but not yet enforced. A General instance can run shell commands through
deepagents' `execute`: on the host by default, or via `docker exec` in a running
container when `STIGMERGY_EXEC_BACKEND=docker` is configured (see README "Shell
execution backends"). Execution **inside the sandbox** is **(planned)**.

---

## What it is

The **General** agent is the execution worker of the dynamic graph. There is **one
template**, and **one instance per dynamic-graph node**. Each instance is configured for
its node: its own **skills** (tools), its own instructions, and its own inputs.

This is the "dynamic change" the design calls for: a General agent is not a fixed
worker. Its skill set is chosen for the node it occupies, so a node that writes code and
a node that runs tests are both General agents with different skills.

```text
                    General template
                    ├── base instructions
                    ├── tool-permission envelope
                    └── message/state contract
                             │
      ┌──────────────────────┼──────────────────────┐
      ▼                      ▼                      ▼
  node "implement"       node "test"           node "review"
  General instance       General instance      General instance
  skills: read/write/    skills: read,         skills: read,
          edit/grep              grep, search          search, grep
```

---

## Skills are dynamic

A node's skills are declared in its `NodeManifest` entry (`contracts/interfaces.md`
§3.2):

```jsonc
{ "id": "test_1", "agent": "general", "task_id": "2",
  "skills": ["read_file", "grep"],
  "instructions": "Run the test suite; report pass/fail per case." }
```

The envelope is `GENERAL_ENVELOPE` (`src/contracts/envelope.py`):

```text
ls, read_file, write_file, edit_file, delete, glob, grep, execute, search, fetch_url, run_query
```

`execute` and `delete` are in the envelope: a General node may run shell commands in the
workspace with `execute` and remove files with `delete`. `workflow.node()` rejects a
skill outside the envelope with `E_SKILL_DENIED`.

**Today the declaration is not enforced.** `build_general_agent` always builds the same
instance: deepagents' default filesystem tools — including `execute` and `delete` — plus
the shared `search`, `fetch_url` and `run_query`. A node's `skills` list is stored and
validated, but it does not yet narrow the tools the instance receives; every General
instance gets the full default tool set.

`execute` runs on the host through `LocalShellBackend` with the working directory at the
workspace root by default. `virtual_mode` confines only the filesystem tools; it does not
restrict the shell. `inherit_env=False` scrubs the inherited environment so the shell
does not see the process's secrets. With `STIGMERGY_EXEC_BACKEND=docker`, `execute` runs
through `DockerExecBackend` via `docker exec` in an already-running container whose
working directory is bind-mounted from the workspace root; file tools stay on the host
and startup checks fail closed. See the README section "Shell execution backends" and
`benchmarks/featurebench/README.md`.

Typical General variants:

| Variant | Typical skills | Purpose |
|---|---|---|
| **implement** | `read_file`, `write_file`, `edit_file`, `grep`, `glob` | write or change code/content |
| **tester** | `read_file`, `grep`, `search` | inspect results and report per-case findings |
| **research** | `search`, `fetch_url`, `read_file` | gather documents for a node |
| **review** | `read_file`, `grep`, `search` | inspect a produced artifact against a task |

These are **variants of one template**, not separate agents: same state contract, same
envelope, different skill selection and instructions.

---

## Execution contract

Each General instance:

1. **receives** a rendered prompt: the node's task (id, description, relevant files),
   its instructions, its route targets and the structured results of the nodes that
   already ran (`src/builder/prompts.py`);
2. **acts** using the tools it was built with;
3. **returns** a `NodeResult` as a typed tool call — `summary`, `next_node`, `reason`
   and, when returning to a node that already ran, `problem`. The graph routes on
   `next_node`.

It is built with `ToolStrategy(<JSON Schema>)`, so the final answer is the structured
object, not prose. The caller may pass a `NodeResult` subclass with extra fields; its
JSON Schema is what the model fills. The General instance does not write to SQLite; the
harness persists its structured result into the run's `RunReport.node_outputs`.

It will run **inside the sandbox** (`components/sandbox.md`) once dynamic-graph
execution exists. Today only the Builder's authoring step is isolated; General node
execution, including `execute`, runs on the host by default and is not sandboxed (or in
a configured Docker container when the opt-in Docker execution backend is enabled). The
Planner's read-only `execute` is likewise unsandboxed on the host.

---

## Why one template, not many agents

- **Uniformity.** Every node honours the same state and result contract, so the Builder
  can wire any node to any node.
- **Dynamic skills.** Capability is a per-node property, not a class hierarchy, so the
  Planner's plan — not the developer — decides what each step can do.
- **Auditability.** One template means one place to reason about tool permissions and one
  place to change the execution contract.

---

## Boundaries

- A General instance **does not** plan the whole run and **does not** build the graph.
- A General instance **does not** validate the run — the Judger does.
- A General instance **cannot** be granted a tool outside the template envelope.

---

## Status: implemented vs. planned

**Implemented today**

- `src/general/prompts.py` — the base execution policy: read before writing, smallest
  change, report what changed / result / blockers, never plan the run.
- `src/general/agents.py` —
  `build_general_agent(*, instructions: str, output_schema: dict[str, Any])`, plus a
  module-level `general` instance built with `DEFAULT_INSTRUCTIONS` and
  `NodeResult.model_json_schema()`. Both use `deepagents` with `MemorySaver` and
  `TodoListMiddleware`.
- `src/general/prompts.py` — the base execution policy (read before writing, smallest
  change, return the structured result, never plan or build the run) and
  `DEFAULT_INSTRUCTIONS` for the standalone instance.
- Structured output: `ToolStrategy(output_schema)` means a node's answer is a filled
  `NodeResult`, not prose.
- Tools: the deepagents default filesystem built-ins (`ls`, `read_file`, `write_file`,
  `edit_file`, `delete`, `glob`, `grep`, `execute`) plus the shared `search`, `fetch_url`,
  `run_query` from `src/tools.py`. `ask_human` is planner-only. `run_query` is for
  application/workspace SQLite files only; it refuses the project store
  (`.stigmergy/stigmergy.db`, `DB_PATH` override) with
  `ERROR: the stigmergy database is available only to the Judger.` `DATABASE_GUIDE`
  (`src/storage/description.py`) is not appended to the General system prompt; only the
  Judger receives it.
- `GENERAL_MODEL` in `.env` gives the worker its own model; it is required
  (`st.general_model` = `API_PROVIDER:GENERAL_MODEL`).

**Planned**

- Per-node skill restriction: a node's `skills` are declared and validated against the
  envelope, but every instance still receives the same shared tool set. The shared
  provider `HarnessProfile` (registered via `ensure_harness_profile()` in `src/harness.py`,
  called by each agent module) only disables the general-purpose subagent and excludes no
  tools, and deepagents has no per-instance exclusion mechanism.
- Sandboxed execution: General's `execute` runs on the host by default (cwd at the
  workspace root, `inherit_env=False` scrubs the environment) and is not sandboxed;
  `virtual_mode` does not restrict the shell. The opt-in Docker backend
  (`STIGMERGY_EXEC_BACKEND=docker`) runs only `execute` in a running container; file
  tools stay on the host. A container-grade sandbox is still required for node execution.
- Dynamic-graph execution: `GeneralNodeFactory` can build a per-node instance from a
  manifest, but nothing runs a compiled graph yet.

---

## Cross-references

- `NodeManifest` node/skills shape: [`contracts/interfaces.md`](../contracts/interfaces.md) §3.2.
- Where instances execute: [`sandbox.md`](./sandbox.md) (planned).
- Who builds the graph: [`builder.md`](./builder.md).
- Dynamic-graph lifecycle: [`ARCHITECTURE.md`](../ARCHITECTURE.md) §5.
