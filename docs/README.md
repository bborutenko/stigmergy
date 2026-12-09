# stigmergy Documentation

This folder documents the **target architecture** of **stigmergy** — an educational
project exploring a **hybrid multi-agent system** built on a **fixed (static) graph**
that, at runtime, generates and executes a **dynamic graph** of sandboxed agents.

The short version of the idea:

> A **Planner** agent is given a goal and the freedom to decompose it into a complete,
> ordered set of tasks. Those tasks are persisted to a local **SQLite** store. A
> **Builder** agent reads the plan, compiles it into a **dynamic LangGraph**, and runs
> that graph — whose nodes are **General** agents — inside a **sandbox**, under a hard
> step/token **budget**. A **Judger** agent then compares the run's final report against
> the tasks and conditions the Planner wrote and decides whether the run passed or must
> loop back to the start.

## Where this comes from

- **Source of truth for the design:** the project owner's description of the intended
  agent flow (this documentation was written from it, not reverse-engineered from code).
- **Current code:** `src/` — today it contains the **Planner** agent, the **General**
  execution template and the terminal UI; the **Builder** and **Judger** are not
  implemented yet. Every artifact that does not exist in code is marked **(planned)**.
- **Reference style:** the `ALP-Scale-Up/docs` documentation set — same file layout,
  same "target vs. code" convention, same glossary-first approach.

## How this is organized

```text
docs/
├── README.md               # This file — the map of the documentation
├── ARCHITECTURE.md         # System overview, the two graphs, end-to-end data flow
├── CONCEPTS.md             # Glossary — terms/abstractions used everywhere else
├── roadmap.md              # What is delivered, in order, vs. what is deferred
├── components/             # How each subsystem works (target state)
│   ├── planner.md          # The Planner agent — plan generation + task persistence
│   ├── builder.md          # The Builder agent — GraphSpec compilation + run + budget
│   ├── judger.md           # The Judger agent — validation + loop-back decision
│   ├── general-agent.md    # The General agent template — dynamic per-node skills
│   ├── sandbox.md          # Isolated execution environment for the dynamic graph
│   ├── storage.md          # SQLite schema, artifacts, lifecycle
│   └── tui.md              # Terminal UI (current planner TUI + planned multi-agent view)
└── contracts/              # Stable interfaces & design decisions
    ├── interfaces.md       # Plan / Task / GraphSpec / RunReport / Verdict contracts
    └── decisions.md        # ADR-style log of architectural decisions
```

## Where to start

- **New to the project?** Read `ARCHITECTURE.md` first, then `CONCEPTS.md`.
- **Want the flow of a single run?** `ARCHITECTURE.md` §4–§6.
- **Working on one agent?** Go straight to its file in `components/`.
- **Wiring two agents together?** Read `contracts/interfaces.md` — the Plan, Task,
  GraphSpec, RunReport and Verdict contracts live there.
- **Wondering why a decision was made?** Check `contracts/decisions.md`.
- **What exists today vs. what is planned?** `roadmap.md`.

## Conventions

- Each `components/*.md` file documents **one agent or subsystem only** —
  cross-agent concerns belong in `ARCHITECTURE.md`.
- `contracts/interfaces.md` describes only the **stable, cross-agent surfaces** —
  internal helpers belong in the relevant `components/` file.
- Architectural decisions go in `contracts/decisions.md`, not scattered across
  component docs.
- **Language:** English, matching the reference documentation set. Domain terms are
  defined once in `CONCEPTS.md` and reused verbatim.
- **Target vs. code:** these docs describe the *target* state. Where a described
  artifact does not yet exist in code, it is marked **(planned)**.
