# Stigmergy

An educational project exploring a **hybrid architecture for multi-agent systems** built
with [LangChain](https://python.langchain.com/), [LangGraph](https://langchain-ai.github.io/langgraph/)
and [deepagents](https://github.com/langchain-ai/deepagents).

## Core idea

The system uses a **fixed, predefined (static) graph** as its backbone. Inside it, an AI
**Planner** agent is given a free-form goal and the freedom to decompose it into a
complete, ordered plan of tasks. The tasks are persisted to a local **SQLite** store. A
**Builder** agent then compiles the plan into a **dynamic LangGraph** — whose nodes are
sandboxed **General** agents — and runs it under a step/token **budget**. Finally a
**Judger** agent compares the run's report against the persisted tasks and either ends the
run or loops back to the start with the discrepancies.

There are four agent roles:

- **Planner** — turns the goal into `description / tasks / sequence`.
- **Builder** — builds the dynamic graph from the plan, runs it in a sandbox, enforces the budget.
- **Judger** — validates the result against the persisted plan; loops back on failure.
- **General** — the per-node execution agent, instantiated from one template with dynamic skills.

## Documentation

Full architecture, concepts, component deep dives and contracts live in **[`docs/`](./docs/README.md)**:

- [`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md) — the two graphs and the end-to-end flow.
- [`docs/CONCEPTS.md`](./docs/CONCEPTS.md) — the glossary.
- [`docs/components/`](./docs/components/) — Planner, Builder, Judger, General agent, sandbox, storage, TUI.
- [`docs/contracts/`](./docs/contracts/) — data contracts and the ADR log.
- [`docs/roadmap.md`](./docs/roadmap.md) — delivery order and deferrals.

> The repository currently implements the **Planner** agent and its **terminal UI**, the
> **General** template, the shared **contracts**, the **workflow** authoring library, the
> **authoring sandbox**, the **compiler** and the **Builder's build phase**. Dynamic-graph
> execution, budget enforcement, the static graph, the Judger and SQLite are documented as
> the **target** state and marked `(planned)`.

## Stack

- Python 3.14, managed with [uv](https://docs.astral.sh/uv/)
- LangChain, LangGraph, deepagents, Pydantic / pydantic-settings
- Textual (terminal UI)

## Project layout

```
src/
  main.py        # entry point: StigmergyApp — wires the TUI to the graph
  tui/           # terminal UI package
    app.py       #   TUIApp — app-agnostic Textual shell
    stream.py    #   stream rendering (line buffering, tool/interrupt formatting)
  planner/       # planner agent (agents.py, prompts.py, tools.py)
  general/       # General execution template (agents.py, prompts.py)
  contracts/     # pure pydantic contracts shared by every package
  workflow/      # the authoring DSL generated graph.py imports; launcher.py
  sandbox/       # isolated child process for one authoring attempt
  builder/       # Builder agent, session, tools, check ladder, compiler
  storage/       # file-based ArtifactStore under .stigmergy/runs/
  judger/        # placeholder package (planned)
  config/        # settings.py (pydantic-settings) and logging.py (log setup)
  tools.py       # tools shared by the planner and General agents
tests/           # pytest suite (contracts, workflow, sandbox, builder)
pytest.ini
```

## Getting started

```bash
uv sync
# fill in API_KEY, API_PROVIDER, PLANNER_MODEL, GENERAL_MODEL, BUILDER_MODEL and JUDGER_MODEL in .env
uv run python src/main.py
```

### Working on another folder

By default the run works on the folder it is started from. `--workspace` moves it:

```bash
uv run python src/main.py --workspace ~/projects
```

The agents' file tools, the relative paths given to `search` / `run_query`, and the
run artifacts (`.stigmergy/runs/`) all live under that folder. The same value can be set
once through the environment, in which case it is the default for `--workspace`:

```bash
WORKSPACE_ROOT=~/projects uv run python src/main.py
```

The folder must exist; the CLI exits with status 2 if it does not. The workspace is shown
as the first line of the terminal UI, so it is always clear which folder a run touched.

## Configuration and logging

All settings live in [`src/config/settings.py`](./src/config/settings.py) (a
pydantic-settings `Settings` class) and are read from the environment or `.env`. The
required model and provider keys are described in [Getting started](#getting-started).
Logging setup lives in [`src/config/logging.py`](./src/config/logging.py).

### Log file

Logs are written to a single file, **file only** — the application installs no
console/stdout/stderr handler, so the terminal UI stays clean:

```
<workspace>/.stigmergy/logs/stigmergy.log
```

`<workspace>` is the folder resolved by `main`: `--workspace`, else `WORKSPACE_ROOT`, else
the current directory (see [Working on another folder](#working-on-another-folder)). Logging
is configured only after that folder is validated, so an invalid workspace exits without
creating a log. The `.stigmergy/` directory is local runtime state and is gitignored.

### Log settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `LOG_LEVEL` | `INFO` | Minimum level written to the file. One of `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`; any other value is a settings error. |
| `LOG_MAX_BYTES` | `5000000` | Size in bytes at which the log file rotates. |
| `LOG_BACKUP_COUNT` | `5` | Number of rotated backups to keep. |

Rotation uses the standard library's `RotatingFileHandler`. With a positive
`LOG_BACKUP_COUNT`, the file is rolled over when it reaches `LOG_MAX_BYTES`, a new one is
started, and that many old files are retained (older ones are deleted). `LOG_BACKUP_COUNT=0`
disables rollover entirely: the single file keeps growing past `LOG_MAX_BYTES` without bound.

### What is logged

Records cover application runs, phase and node progress, routing and retry decisions, and
handled errors (with tracebacks). The log deliberately does **not** include secrets or API
keys, goals, prompts or message contents, model payload bodies, or graph source.

```bash
LOG_LEVEL=DEBUG LOG_MAX_BYTES=1000000 uv run python src/main.py
```

## Run the tests

```bash
uv run pytest -q
```

`pytest.ini` sets `pythonpath = src` and
`testpaths = tests`; the tests need no API key and no network.

## License

Released under the [MIT License](./LICENSE).
