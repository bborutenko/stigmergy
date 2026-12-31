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
- [`docs/components/`](./docs/components/) — Planner, Builder, Judger, General agent, sandbox, storage, MCP server.
- [`docs/contracts/`](./docs/contracts/) — data contracts and the ADR log.
- [`docs/roadmap.md`](./docs/roadmap.md) — delivery order and deferrals.

> The repository implements the **Planner** agent, the **General** template, the shared
> **contracts**, the **workflow** authoring library, the **authoring sandbox**, the
> **compiler**, the **Builder**, the **static graph**, the **Judger** and the stdio
> **MCP server** exposing the `run` and `run_from_plan` tools. Persistent state is kept in
> a local **SQLite** database via `SQLiteStore` (`src/storage/sqlite.py`).

## Stack

- Python 3.14, managed with [uv](https://docs.astral.sh/uv/)
- LangChain, LangGraph, deepagents, Pydantic / pydantic-settings
- MCP (Model Context Protocol) stdio server

## Project layout

```
src/
  main.py        # entry point: launches the stdio MCP server
  server.py      # MCP server with two tools: run and run_from_plan
  runner.py      # run_goal / run_from_plan: invoke the static graph, return RunResult
  events.py      # semantic progress events for graph runs
  workspace/     # workspace root, paths, change records and deepagents backend
  middlewares/   # shared read-cache, change capture and filesystem middleware
  planner/       # planner agent (agents.py, prompts.py)
  general/       # General execution template (agents.py, prompts.py)
  contracts/     # pure pydantic contracts shared by every package
  graph/         # static plan → build → execute → judge graph
  workflow/      # the authoring DSL generated graph.py imports; launcher.py
  sandbox/       # isolated child process for one authoring attempt
  builder/       # Builder agent, session, tools, check ladder, compiler
  storage/       # SQLite store (Store protocol + SQLiteStore)
  judger/        # Judger agent, session, tools
  config/        # settings.py (pydantic-settings) and logging.py (log setup)
  tools.py       # tools shared by the planner and General agents
tests/           # pytest suite (contracts, workflow, sandbox, builder, graph, ...)
pytest.ini
```

## Getting started

```bash
uv sync --extra providers
# fill in API_KEY, API_PROVIDER, PLANNER_MODEL, GENERAL_MODEL, BUILDER_MODEL and JUDGER_MODEL
# in the repository-root .env
uv run python src/main.py
```

`src/main.py` runs the **stdio MCP server**. It exposes exactly two tools:

- `run(goal, context=None)` — full `plan → build → execute → judge` cycle, with retries.
- `run_from_plan(plan)` — skips the Planner and starts at `build` with the supplied `Plan`.

Both return a `RunResult` (`run_id`, `attempt`, `status` = `passed | not_passed | failed`,
`passed`, `summary`, `error`, and the last attempt's `plan` / `manifest` / `failure` /
`report` / `verdict`, plus `artifacts` — the sorted names of the artifacts recorded in
SQLite for the last attempt). The runner does not materialize artifact files on disk.

### OpenCode / MCP client

Register the server in `opencode.jsonc`:

```jsonc
{
  "mcp": {
    "servers": {
      "stigmergy": {
        "type": "local",
        "command": [
          "uv", "run", "--project", "/Users/bogdanborutenko/source/projects/stigmergy",
          "python", "/Users/bogdanborutenko/source/projects/stigmergy/src/main.py"
        ]
      }
    }
  }
}
```

### Workspace

The server works on the **current working directory** of the process it is started in: the
agents' file tools, the relative paths given to `search` / `run_query`, and the SQLite
database `.stigmergy/stigmergy.db` all live under that workspace. Build artifacts are
stored inside the database, not in a per-run directory; a build attempt's `workspace/` is
an ephemeral temporary directory removed when the attempt ends. `WORKSPACE_ROOT` overrides
it when set. The database location can be overridden separately with `DB_PATH`, which
defaults to
`.stigmergy/stigmergy.db` (a relative path is resolved under the workspace). The MCP
client launches the server with its cwd set to the project you want the run to work on.

Only the **Judger** can query the stigmergy project store. Its `run_query` tool opens
`.stigmergy/stigmergy.db` read-only, and its prompt carries the store schema guide. The
Planner and General agents use a separate shared `run_query` for application/workspace
SQLite files; it refuses the project store with
`ERROR: the stigmergy database is available only to the Judger.` The harness persists
each agent's structured result (plan and tasks, builder source/checks/manifest/failure,
`RunReport` including node results, and `Verdict`) to the store automatically; agents do
not write to SQLite, and agents other than the Judger do not query stored run history.

## Configuration and logging

All settings live in [`src/config/settings.py`](./src/config/settings.py) (a
pydantic-settings `Settings` class) and are read from the environment or the
**repository-root `.env`** (resolved by absolute path from the package, never from the
server's cwd, so a workspace's `.env` is never read). The required model and provider keys
are described in [Getting started](#getting-started).
Logging setup lives in [`src/config/logging.py`](./src/config/logging.py).

### Log file

Logs are written to a single file, **file only** — the application installs no
console/stdout/stderr handler, so the stdio MCP transport stays clean:

```
<workspace>/.stigmergy/logs/stigmergy.log
```

`<workspace>` is `WORKSPACE_ROOT` when set, otherwise the process's current directory (see
[Workspace](#workspace)). Logging is configured when a tool call starts. The `.stigmergy/`
directory is local runtime state and is gitignored.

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

## Shell execution backends

The agent's `execute` tool runs on the local host shell through `LocalShellBackend` by
default. Setting `STIGMERGY_EXEC_BACKEND=docker` redirects **only `execute`** into an
already-running Docker container whose working directory is a bind mount of the host
workspace.

### Environment variables

| Variable | Default | Meaning |
| --- | --- | --- |
| `STIGMERGY_EXEC_BACKEND` | `local` | `local` (host shell via `LocalShellBackend`) or `docker` (`DockerExecBackend`). Any other value is a settings error. |
| `STIGMERGY_DOCKER_CONTAINER` | *(empty)* | Container name. Required and must be non-empty in `docker` mode. |
| `STIGMERGY_DOCKER_WORKDIR` | `/testbed` | Container-side path of the workspace bind mount. Must be an absolute POSIX path other than `/`, with no `..` and no `\`. |
| `STIGMERGY_DOCKER_TIMEOUT_S` | `120` | Default per-command timeout in seconds. Must be an integer `>= 1`. |

The unprefixed aliases `EXEC_BACKEND`, `DOCKER_CONTAINER`, `DOCKER_WORKDIR` and
`DOCKER_TIMEOUT_S` (and the lowercase field names) are also accepted. If both are set,
the prefixed `STIGMERGY_*` name is matched first.

Configuration precedence is: **process environment > repository-root `.env` > defaults**.
A `.env` in the workspace is never read. `Settings` is constructed when
`src/config/settings.py` is imported, so these variables must be set **before launching
the MCP server**; changing them while the server runs has no effect.

### What changes in `docker` mode

- **File tools stay on the host.** `read`, `write`, `edit`, `ls`, `glob`, `grep` and
  `delete` read and write the host workspace exactly as in local mode.
- **Only `execute` runs in the container.** The host `WORKSPACE_ROOT` is bind-mounted at
  `DOCKER_WORKDIR`, so the container and the file tools see the same files.
- **Path aliasing.** A file-tool path under `DOCKER_WORKDIR` (for example
  `/testbed/foo.py`) names the same host file as the workspace-relative path (`foo.py`).
- **Command shape.** Each command is run as an argv list (no host shell is involved):

  ```
  docker exec --workdir <workdir> <container> timeout -k 5s <timeout> bash -lc <command>
  ```

  `bash -lc` is used when `bash` exists in the container (so login profile / `.bashrc`,
  such as `conda activate testbed`, is active); otherwise the backend uses `sh -c`.
- **Output and timeout.** stdout and stderr are merged (`stderr` lines prefixed with
  `[stderr] `), truncated past 100 000 bytes with a truncation notice, and a non-zero
  exit appends `Exit code: <n>`. A command that hits the timeout (default
  `DOCKER_TIMEOUT_S`, or the `timeout` argument passed to `execute`) returns exit code
  `124` with a timeout message. GNU `timeout` sends `SIGKILL` 5 seconds after the
  deadline; the host kills the Docker CLI process group after the timeout plus 10 seconds.

### Startup checks (fail closed)

The backend verifies the environment as it is constructed and raises
`DockerEnvironmentError` on any failure — there is no silent fallback to the host shell.
Because the Planner builds its backend at import time, a misconfiguration fails the
MCP server at startup. Checks run in this order (15 s each):

1. `docker version` — the Docker CLI and daemon are reachable.
2. `docker inspect <container>` — the container exists, `State.Running` is true, and it
   has a bind mount whose host source resolves to `WORKSPACE_ROOT` and whose destination
   is `DOCKER_WORKDIR`.
3. Nonce round-trip — a probe file written under `WORKSPACE_ROOT` must be readable in
   the container at `DOCKER_WORKDIR` (then removed from the host).
4. `timeout --version` — GNU `timeout` must be present in the container (the output must
   mention `GNU`).
5. Shell probe — `sh -c "command -v bash || true"`; a non-zero exit is an error, empty
   output selects `sh -c`.

### Secrets and container lifecycle

- The Docker CLI subprocess receives only this whitelist of host environment variables:
  `PATH`, `HOME`, `DOCKER_HOST`, `DOCKER_CONTEXT`, `DOCKER_CONFIG`, `DOCKER_TLS_VERIFY`,
  `DOCKER_CERT_PATH`, `DOCKER_API_VERSION`, `XDG_RUNTIME_DIR`, `TMPDIR`, `SSH_AUTH_SOCK`.
  `API_KEY` and other host variables are not passed. No `-e` flags are used; the
  container keeps its own image environment.
- Stigmergy **does not create, start or stop containers**. The operator (or a benchmark
  harness) owns the container's lifecycle.

### Example

Start a container with the workspace bind-mounted at `/testbed` (the image must have GNU
`timeout`; `bash` is optional):

```bash
docker run -d --name stigmergy-testbed \
  --mount type=bind,source="$PWD",target=/testbed \
  --workdir /testbed \
  <image> sleep infinity
```

Then launch the MCP server with the workspace and container settings:

```bash
WORKSPACE_ROOT="$PWD" \
STIGMERGY_EXEC_BACKEND=docker \
STIGMERGY_DOCKER_CONTAINER=stigmergy-testbed \
STIGMERGY_DOCKER_WORKDIR=/testbed \
STIGMERGY_DOCKER_TIMEOUT_S=120 \
uv run python src/main.py
```

The same four variables can go in the repository-root `.env` instead of the command
line.

## Run the tests

```bash
uv run pytest -q
```

`pytest.ini` sets `pythonpath = src` and
`testpaths = tests`; the tests need no API key and no network.

## License

Released under the [MIT License](./LICENSE).
