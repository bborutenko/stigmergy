# Sandbox

> Path: **`src/sandbox/`** *(planned)* · execution environment for the dynamic graph

**Status:** **(planned)**. This file defines the isolation model the dynamic graph runs
under.

---

## What it is

The **sandbox** is the isolated environment where the Builder executes a `GraphSpec` and
where its **General** agents run. The static graph orchestrates outside the sandbox; only
the model-generated work runs inside it.

The sandbox exists because the dynamic graph is **generated at runtime**: the system is
executing a graph it did not ship with, so its blast radius must be bounded by
construction, not by trusting the generated nodes.

---

## Isolation dimensions

| Dimension | Policy |
|---|---|
| **Filesystem** | Each run gets its own working directory under the run's artifact root. Paths outside it are not writable. |
| **Tools** | A node may call only the skills granted in its `GraphSpec` entry, and only those inside the General template envelope. |
| **Network** | Default-deny, with an explicit allow-list (e.g. the model provider, package registries only when a node is granted an install step). |
| **Process** | The graph runs in a child process/container; a crash or a kill does not take down the static graph. |
| **Resources** | CPU/memory/time limits per run, in addition to the step/token **budget** (`components/builder.md`). |
| **Secrets** | The sandbox receives only the credentials a node needs; host environment variables are not inherited wholesale. |

The exact mechanism (subprocess + OS sandbox, container, or a managed runner) is an
implementation choice left open by this document; the dimensions above are the
requirements (`ADR-7`).

---

## Lifecycle

```text
Builder.run_graph(spec)
   │
   ├─ create run workspace (artifact root)
   ├─ apply tool allow-list + network policy + resource limits
   ├─ instantiate one General agent per node
   ├─ stream steps/tokens to the budget guard
   ├─ on END  → collect RunReport + artifacts, tear down
   └─ on breach/error → abort, collect diagnostics, tear down
```

Tear-down is unconditional: a run never leaves a live sandbox behind.

---

## Artifacts

Everything a run produces is written under its artifact directory and referenced from
SQLite (`components/storage.md`):

- the compiled-graph description and the `GraphSpec`;
- per-node logs;
- produced files / diffs;
- the test reports the Judger may read.

---

## Non-goals

- **Not multi-tenant.** The sandbox isolates a *run*, not multiple *users*. Hosting
  several untrusted users is out of scope for v1.
- **Not a security boundary against a hostile model provider.** It bounds what generated
  code can touch on the host; it does not defend against a compromised model endpoint.
- **Not persistent.** The sandbox is per run and torn down afterwards.

---

## Status: implemented vs. planned

**Implemented today:** nothing.

**Planned**

- `src/sandbox/` with workspace creation, policy application, process isolation, metric
  streaming, and unconditional tear-down.
- The artifact-root layout referenced by `storage.md`.

---

## Cross-references

- Who launches it: [`builder.md`](./builder.md).
- What runs inside: [`general-agent.md`](./general-agent.md).
- Budget that overlays the resource limits: [`builder.md`](./builder.md), `ADR-4`.
- Isolation decision: [`contracts/decisions.md`](../contracts/decisions.md) `ADR-7`.
