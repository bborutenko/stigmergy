# stigmergy Documentation

This folder documents **stigmergy** — an educational project exploring a **hybrid
multi-agent system** built on a **fixed (static) graph** that, at runtime, generates a
**dynamic graph** of sandboxed agents. Graph generation is implemented; executing that
graph is not, and the docs say so.

The short version of the idea:

> A **Planner** agent is given a goal and the freedom to decompose it into a complete,
> ordered set of tasks. A **Builder** agent turns that plan into a dynamic LangGraph —
> authored as a small `graph.py` against the DSL in `src/workflow/`, checked by a
> sandboxed verification ladder, and pinned as a `GraphManifest` — whose nodes are
> **General** agents. Executing that graph under a hard per-node step/token **budget**
> inside a **sandbox**, and a **Judger** agent deciding pass or loop-back, are designed
> but not implemented.

## Where this comes from

- **Source of truth for the design:** the project owner's description of the intended
  agent flow, plus the implemented contracts in `src/contracts/`.
- **Current code:** `src/` — the **Planner** agent, the **General** execution template,
  the workflow authoring DSL, the authoring sandbox, the **Builder**'s build phase, the
  file artifact store, and the terminal UI. Dynamic-graph execution, budget enforcement,
  the Judger and the SQLite store are not implemented. Every artifact that does not exist
  in code is marked **(planned)**.
- **Reference style:** the `ALP-Scale-Up/docs` documentation set — same file layout,
  same "target vs. code" convention, same glossary-first approach.

## How this is organized

```text
docs/
├── README.md               # This file — the map of the documentation
├── ARCHITECTURE.md         # System overview, the two graphs, end-to-end data flow
├── CONCEPTS.md             # Glossary — terms/abstractions used everywhere else
├── roadmap.md              # What is delivered, in order, vs. what is deferred
├── components/             # How each subsystem works (implemented parts + planned design)
│   ├── planner.md          # The Planner agent — plan generation + task persistence
│   ├── builder.md          # The Builder agent — authoring DSL, sandbox, verification ladder
│   ├── judger.md           # The Judger agent — validation + loop-back decision
│   ├── general-agent.md    # The General agent template — per-node schemas and instructions
│   ├── sandbox.md          # Authoring sandbox (dynamic node execution planned)
│   ├── storage.md          # File artifact store now, SQLite schema planned
│   └── tui.md              # Terminal UI (current planner TUI + planned multi-agent view)
├── contracts/              # Stable interfaces & design decisions
│   ├── interfaces.md       # Plan / Task / GraphManifest / NodeResult / Verdict contracts
│   └── decisions.md        # ADR-style log of architectural decisions
└── diagrams/               # Call graphs: entry point → called functions, by owner class
    ├── README.md           # Which diagram answers which question
    ├── 01-entry-point.*    # CLI start → Textual loop → a run, and everything it reaches
    ├── 02..08-*.mmd/.svg   # Graph build, the four phases, the build session, the dynamic run
    ├── call-tree.txt       # The same chains as greppable text
    ├── callgraph.py        # The AST call-graph resolver behind all of it
    └── generate.py         # Regenerates the .mmd/.svg set
```

## Where to start

- **New to the project?** Read `ARCHITECTURE.md` first, then `CONCEPTS.md`.
- **Want to see the flow instead of reading it?** `diagrams/README.md` — open
  `diagrams/01-entry-point.svg` to follow execution from the command line down.
- **Want the flow of a single run?** `ARCHITECTURE.md` §4–§6.
- **Working on one agent?** Go straight to its file in `components/`.
- **Wiring two agents together?** Read `contracts/interfaces.md` — the Plan, GraphManifest,
  NodeResult and Verdict contracts live there.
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
- **Target vs. code:** these docs describe the design and say which parts exist. Where a
  described artifact does not yet exist in code, it is marked **(planned)**.
