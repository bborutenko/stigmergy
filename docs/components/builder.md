# Builder

> Path: **`src/builder/`** *(planned)* · static-graph node `planner_builder` (role B)

**Status:** **(planned)**. No builder code exists today. This file defines the target
design.

---

## What it does

The Builder turns the Planner's **ordered plan** into an executable **dynamic LangGraph**
and runs it. It is the bridge between *what should happen* (the plan) and *what actually
happens* (the run):

1. **Compile** — translate `Plan.plan` into a `GraphSpec` (nodes, edges, conditional
   edges/loops, per-node General-agent configuration, budget).
2. **Estimate** — derive the `Budget` (`max_steps`, `max_input_tokens`,
   `max_output_tokens`) before launch.
3. **Execute** — launch the dynamic graph inside the **sandbox**, instantiating one
   **General** agent per node.
4. **Guard** — enforce the budget over the whole execution.
5. **Report** — produce the `RunReport` (the dynamic graph's final report + metrics).

The Builder does **not** re-plan. If the plan is wrong, the Judger loops back to the
Planner; the Builder builds what the Planner wrote.

---

## Inputs and outputs

| Direction | Artifact | Notes |
|---|---|---|
| in | `Plan` | from the Planner, same node, immediately before |
| out | `GraphSpec` | persisted to SQLite `graph_specs` |
| out | `Budget` | part of the `GraphSpec` |
| out | `RunReport` | persisted to SQLite `runs`; consumed by the Judger |

---

## Tools the Builder needs

The Builder is itself an agent with tools — this is what lets it "build a graph" rather
than follow a hard-coded template:

| Tool | Purpose |
|---|---|
| `create_graph(spec) -> GraphSpec` | validate and materialise a `GraphSpec`; compile it to a runnable LangGraph |
| `run_graph(spec, budget) -> RunReport` | execute a compiled graph in the sandbox under the budget |
| `estimate_budget(plan) -> Budget` | derive step/token ceilings from the plan |
| `inspect_sandbox(run_id)` | read sandbox artifacts/logs while debugging a failed launch |

The exact tool signatures are in `contracts/interfaces.md` §5.

---

## The `GraphSpec`

A `GraphSpec` is a **declarative** description, not a compiled object. It is what the
Builder persists and what the sandbox runs. Its full schema is in
`contracts/interfaces.md` §3; its shape is:

```jsonc
{
  "nodes": [
    { "id": "implement_1", "agent": "general",
      "task_id": "1",
      "skills": ["read_file", "write_file", "edit_file"],
      "instructions": "Implement the health route as described in task 1." },
    { "id": "test_1", "agent": "tester",
      "skills": ["read_file", "run_shell"],
      "instructions": "Run the test suite and report pass/fail per case." }
  ],
  "edges": [
    { "from": "implement_1", "to": "test_1" }
  ],
  "conditional_edges": [
    { "from": "test_1", "router": "tests_passed",
      "on_true": "END", "on_false": "implement_1" }
  ],
  "entry": "implement_1",
  "budget": { "max_steps": 40, "max_input_tokens": 300000, "max_output_tokens": 120000 }
}
```

Notes:

- **`agent`** names the General-agent template variant for the node. Every node is a
  General agent (`components/general-agent.md`); `"tester"` above is a General variant
  whose skills include shell/test execution.
- **`skills`** are the node's dynamic capability set, chosen for that node — not a fixed
  property of the template.
- **`conditional_edges`** are how **loops** are expressed. A loop is a first-class part
  of the dynamic graph, not a special case in the static graph.

---

## Loops

A dynamic graph may loop. The canonical example is a verification node whose failure
routes back to the implementation node:

```text
implement ──▶ run_tests ──(pass)──▶ finalize ──▶ END
                  │
                  └──(fail, retries < N)──▶ implement
```

The Builder encodes this from the plan's verification steps. The retry bound is part of
the spec (so a loop cannot run forever); the **budget guard** is the outer safety net if
it does.

---

## The budget guard

Before launch, the Builder estimates:

- **steps** — how many super-steps the graph is expected to take;
- **input tokens** — the cumulative prompt-side tokens;
- **output tokens** — the cumulative completion-side tokens.

During launch, the guard tracks actual consumption against the budget and **aborts the
dynamic graph** the moment a ceiling is crossed.

**On breach (v1):** the dynamic graph stops, the run is marked
`status = failed`, `reason = budget_exceeded`, and the static graph does **not** enter
the Judger. This is a deliberate v1 choice ("the graph just stops and the work ends with
an error"); re-planning under a larger budget or routing the breach to the Judger is
**deferred** (`ADR-4`, `roadmap.md`).

---

## Sandbox launch

The Builder never runs generated nodes in its own process. It hands the `GraphSpec` to
the sandbox, which:

- gives the run its own working directory;
- applies the node's tool allow-list;
- applies the network policy and resource limits;
- streams execution metrics back to the guard.

See `components/sandbox.md`.

---

## Boundaries

- The Builder **does not** decide *what* to do — only *how to run* what the Planner said.
- The Builder **does not** validate success — the Judger does, against SQLite.
- The Builder **does not** retry a budget breach — v1 is terminal.
- The Builder **does not** keep the compiled graph across runs; only the `GraphSpec` is
  persisted (see `components/storage.md`).

---

## Status: implemented vs. planned

**Implemented today:** nothing (the package does not exist).

**Planned**

- `src/builder/` package with the four tools above.
- `Plan → GraphSpec` compilation, including conditional edges for verification loops.
- Budget estimation and the runtime guard.
- Sandbox launch and `RunReport` assembly.

---

## Cross-references

- `GraphSpec`/`Budget`/`RunReport` schemas: [`contracts/interfaces.md`](../contracts/interfaces.md) §3–§5.
- The plan it consumes: [`planner.md`](./planner.md).
- The agents it instantiates: [`general-agent.md`](./general-agent.md).
- Where it runs: [`sandbox.md`](./sandbox.md).
- Budget decision: [`contracts/decisions.md`](../contracts/decisions.md) `ADR-4`.
