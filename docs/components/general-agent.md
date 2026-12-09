# General agent

> Path: **`src/general/`** · runs inside the dynamic graph · one instance per node

**Status:** the **template is implemented** (`src/general/agents.py`, `prompts.py`): a
default `general` instance plus `build_general_agent(instructions=...)` for per-node
instances. Per-node **skill selection** and execution **inside the sandbox** are
**(planned)**.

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
  General instance       General variant       General instance
  skills: read/write/    skills: read,         skills: read,
          edit/grep              run_shell             search, read_artifact
```

---

## Skills are dynamic

A node's skills are declared in its `GraphSpec` entry (`contracts/interfaces.md` §3):

```jsonc
{ "id": "test_1", "agent": "general", "task_id": "2",
  "skills": ["read_file", "run_shell", "read_artifact"],
  "instructions": "Run the test suite; report pass/fail per case." }
```

The template enforces the **envelope** — which tools a General variant may be granted at
all — and the node's `skills` select a subset. The Planner/Builder never grants a tool
outside the envelope.

Typical General variants:

| Variant | Typical skills | Purpose |
|---|---|---|
| **implement** | `read_file`, `write_file`, `edit_file`, `grep`, `glob` | write or change code/content |
| **tester** | `read_file`, `run_shell`, `read_artifact` | run a test suite, report per-case results |
| **research** | `search`, `fetch_url`, `read_file` | gather documents for a node |
| **review** | `read_file`, `search`, `read_artifact` | inspect a produced artifact against a task |

These are **variants of one template**, not separate agents: same state contract, same
envelope, different skill selection and instructions.

---

## Execution contract

Each General instance:

1. **receives** its node's task (id + description + relevant docs) and the outputs of its
   predecessor nodes;
2. **acts** using only its granted skills;
3. **returns** a node result to the graph — text, a file change, a test report, or a
   structured result — which the next node consumes.

It runs **inside the sandbox** (`components/sandbox.md`), so it cannot exceed its tool
allow-list, its network policy or its resource limits.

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
- `src/general/agents.py` — `build_general_agent(instructions=...)` and a
  default `general` instance, built on `deepagents` with `MemorySaver` and
  `TodoListMiddleware`.
- Tools: the deepagents filesystem built-ins plus the shared `search`, `fetch_url`,
  `run_query` from `src/tools.py`. `ask_human` is planner-only.
- `GENERAL_MODEL` in `.env` gives the worker its own model; it is required
  (`st.general_model` = `API_PROVIDER:GENERAL_MODEL`).

**Planned**

- Per-node skill selection: today every instance gets the same envelope, because
  `HarnessProfile` exclusions are registered per provider, not per instance.
- `run_shell` / `execute`: intentionally **not granted** until `src/sandbox/` exists —
  a General node must not run commands against the host.
- Wiring from `GraphSpec.nodes[*].agent`/`skills` to a configured instance, and a
  structured node-result contract for the next node.

---

## Cross-references

- `GraphSpec` node/skills shape: [`contracts/interfaces.md`](../contracts/interfaces.md) §3.
- Where instances execute: [`sandbox.md`](./sandbox.md).
- Who builds the graph: [`builder.md`](./builder.md).
- Dynamic-graph lifecycle: [`ARCHITECTURE.md`](../ARCHITECTURE.md) §5.
