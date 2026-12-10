# Call graphs

Who calls whom, starting from an entry point. Each box is a function or method, and each box
sits inside a frame naming its owner — so a box already tells you **which class it belongs
to**. Arrows point from caller to callee.

```
open 01-entry-point.svg
```

## The eight diagrams

| # | File | Root | Answers |
|---|---|---|---|
| 01 | `01-entry-point` | `main.main`, `StigmergyApp.handle_message` | Where execution starts and how a keystroke becomes a run |
| 02 | `02-graph-build` | `build_static_graph` | How the LangGraph graph is assembled: nodes, routers, deps |
| 03 | `03-phase-plan` | `PlanNode.__call__` | What the plan phase does |
| 04 | `04-phase-build` | `BuildNode.__call__` | What the build phase does, down to the check ladder |
| 05 | `05-phase-execute` | `ExecuteNode.__call__` | How the authored workflow is executed |
| 06 | `06-phase-judge` | `JudgeNode.__call__` | What the judge writes and from where it reads |
| 07 | `07-builder-session` | `BuildSession.check` | The authoring session's internals |
| 08 | `08-dynamic-run` | `builder.run.run_graph` | The dynamic graph: compile, targets, routing |

`call-tree.txt` is the same eight trees as plain text at depth 4 — smaller, greppable, and
what you want if you are skimming in a terminal instead of looking at a picture.

## How to read them

- **Frames** group by owner. A frame labelled `graph.static.JudgeNode` holds that class's
  methods; a frame labelled `graph.static` holds module-level functions. A method is never
  orphaned from the class that owns it.
- **Yellow/violet box with a bold border** is the root of the diagram.
- **Solid arrow** — a direct call in the source.
- **Dotted arrow labelled `later`** — a function passed as a value and called elsewhere
  (`call_from_thread(...)`, `run_worker(..., work)`, `functools.partial`). The call is real,
  the timing is not: it happens after the caller returns.
- **Greyscale box with `(class)`** — a class used as a value without a constructor or
  `__call__` being visible from here.

## Regenerating

```bash
python docs/diagrams/generate.py            # all .mmd
python docs/diagrams/generate.py --render   # + .svg (needs node + npx)
```

The roots, depths and manual links live in `CALL_DIAGRAMS` in `generate.py`. To explore
without touching the generated set:

```bash
cd docs/diagrams
python callgraph.py --list                          # every indexed function
python callgraph.py --root BuildSession.check       # text tree, depth 3
python callgraph.py --root BuildSession.check --depth 5 --externals
python callgraph.py --root BuildNode.__call__ --mermaid > /tmp/x.mmd
```

`--depth` counts hops from the root. `--externals` adds the library calls, which is worth it
when you suspect a dependency is hiding in a framework call.

### `--link`: the one place a diagram lies on purpose

A static AST walk cannot see a call that only exists at runtime. `main()` ends in
`StigmergyApp(...).run()`, and `run()` is Textual's; the next thing that happens is
`StigmergyApp.handle_message`, but no line in `main.py` says so. Rather than fake a
resolver, the edge is asserted by hand:

```bash
--link 'main.main>StigmergyApp.handle_message:Textual event loop'
```

Every such edge is dotted and labelled. If you see one, it was added by a human, and
`CALL_DIAGRAMS` in `generate.py` lists all of them.

## How it resolves calls

Static analysis over the AST — the project is never imported, so it works regardless of
whether dependencies are installed.

Resolved: module-level functions and classes; imports, including relative (`from .checks
import run_ladder`) and package re-exports (`from builder import BuildSession` →
`builder.session.BuildSession`); `self.method()` through the class hierarchy; `self.attr
.method()` where `attr`'s type is inferable from a class annotation, an `__init__`
assignment or an annotated parameter; locals whose type comes from a constructor call or an
annotation (`session = BuildSession(...)`); `Cls(...).method()`; lazy imports inside a
function body — that last one is what connects `StigmergyApp.agent` to
`build_default_graph`.

**Not resolved**, and this is the honest limit of the tool:

- Dynamic dispatch — a method called through a `Callable` field or a `TypedDict` value. This
  is why `self.agent.stream` is a leaf: `agent` has no annotation.
- `TypeVar` / `Protocol`-typed parameters.
- Calls into any library. `384` of the edges are these; they are not the project's structure.

`248` functions are indexed, with `265` call edges and `12` callback edges resolved.

## When these are the wrong diagram

They show shape and direction, not behaviour: what a function does with its arguments is not
in the picture. For the state that crosses an agent boundary, read `docs/ARCHITECTURE.md`.
