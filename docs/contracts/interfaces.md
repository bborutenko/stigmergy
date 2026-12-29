# Interfaces — stigmergy (Target)

**Document type:** The **stable, cross-agent surfaces**: the typed artifacts the agents
exchange, the tool signatures they call, the static-graph contract, and the SQLite schema.
Internal helpers belong in the relevant `components/*.md`.

**Status:** `Plan`/`Task`, the dynamic-graph contracts, `RunReport`, the BuildFailure
record, the Builder and Judger tools, the `Verdict`, the static graph and the SQLite
schema are **implemented** (`src/contracts/`, `src/workflow/`, `src/builder/`,
`src/judger/`, `src/graph/`, `src/storage/`). Budget enforcement remains **(planned)**.

> **Reference conventions.** Types are given as Python/Pydantic-shaped schemas; JSON
> examples are illustrative. Status/field names are exact and are reused by the component
> docs. `(planned)` marks an artifact not yet in code.

---

## 1. Conventions

- Pydantic records are **JSON** on the wire and in SQLite (`*_json` columns). Artifact
  content is stored in the `artifacts.content` BLOB; the canonical JSON files are also
  mirrored there.
- Ids: `run_id` is a `uuid4` string; `task_key` is the string task id from the `Plan`;
  `attempt` is a 1-based integer incremented on every static-graph loop.
- Timestamps are ISO-8601 UTC strings.
- Enum-like fields are plain strings with the values listed in the schema.

---

## 2. `Plan` and `Task` (Planner → Builder / Judger)

```python
class Task(BaseModel):
    id: str                     # task_key, unique, e.g. "1"
    description: str            # what to do, how to do it, how to verify it
    relevant_files: list[str] = []
    tools: list[str] = []

class Plan(BaseModel):
    description: str            # project context, problems solved, open questions, overall order
    tasks: list[Task]
    sequence: list[str]         # task ids in execution order, each exactly once
```

- **`sequence`** is an ordered list of task ids, so a plan is acyclic by construction.
  Validation requires every `tasks[*].id` to appear in `sequence` exactly once: no
  duplicates, no unknown ids, no missing tasks. Work that must repeat is expressed as
  separate tasks instead of a loop.
- The Planner emits this object through `ToolStrategy(Plan)` (`response_format`), so the
  final answer is the typed object, not prose.
- A `Plan` is valid only if `sequence` covers every task id and nothing else.
- The model lives in `src/contracts/plans.py` and is imported from the `contracts`
  package everywhere.

Example: see `components/planner.md`.

---

## 3. Dynamic-graph contracts (Builder → compiler / sandbox)

All of these live in `src/contracts/`, which imports no `langchain`, `langgraph`,
`deepagents` or `settings`, so it is usable in a bare `-I` interpreter.

### 3.1 `NodeResult` (every node's final answer)

```python
class NodeResult(BaseModel):
    summary: str            # what the node did, written for the next agent
    next_node: str          # a route target id, or "END"
    reason: str             # why that next node is right
    problem: str | None = None  # required when returning to a node that already ran
```

A node's result is a tool call, not prose: the General instance is built with
`ToolStrategy(<JSON Schema>)`. A Builder may declare a `NodeResult` subclass with extra
fields; its JSON Schema is stored in the manifest and used for that node's instance.

### 3.2 Budget and manifest

```python
class NodeBudget(BaseModel):
    max_steps: int            # >= 1
    max_input_tokens: int     # >= 1
    max_output_tokens: int    # >= 1

class NodeManifest(BaseModel):
    id: str
    task_id: str              # must be a task id in the Plan
    agent: Literal["general"] = "general"   # only "general" exists today
    skills: list[str]         # subset of GENERAL_ENVELOPE
    instructions: str
    output_schema: dict       # JSON Schema of a NodeResult subclass
    budget: NodeBudget

class RouteManifest(BaseModel):
    src: str
    targets: list[str]        # node ids, or "END"
    max_iterations: int       # >= 1; how often a back-edge may be chosen
    on_exhausted: str         # node id or "END"

class GraphManifest(BaseModel):
    schema_version: int
    compiler_version: str
    plan_sha256: str
    entry: str
    nodes: list[NodeManifest]
    routes: list[RouteManifest]
    budget: NodeBudget        # element-wise sum of the node budgets
```

The manifest is **data only**. `src/builder/compiler.py` is the only component that turns
it into a LangGraph.

- A route is keyed by `src`; there is exactly one per node.
- `max_iterations` bounds how many times a transition that closes a cycle may be chosen.
  Once it is spent the run continues at `on_exhausted`. A route with no back-edge uses
  the default `1`.
- `budget` is computed by `Workflow.build()`. **Enforcement is not implemented yet**;
  only declaration and validation exist. Do not document the sum as a runtime cap.

### 3.3 Diagnostics, checks and the ladder

```python
class Rung(StrEnum):
    SOURCE = "source"
    AUTHOR = "author"
    STRUCTURE = "structure"
    COMPILE = "compile"
    DRY_RUN = "dry_run"

class Diagnostic(BaseModel):
    code: str
    message: str                 # at most 300 characters
    path: str | None = None
    line: int | None = None
    node_id: str | None = None
    task_id: str | None = None

class CheckResult(BaseModel):
    rung: Rung
    ok: bool
    diagnostics: list[Diagnostic] = []
    manifest: GraphManifest | None = None   # present when compile or later passed
    trace: list[str] = []                   # visited node ids; dry run only
    duration_ms: int = 0
```

The ladder runs the rungs in order and stops at the first failure. Every rung returns a
`CheckResult`; none raises for a problem in the authored artifact.

### 3.4 `BuildFailure`

```python
FailureReason = Literal["repairs_exhausted", "no_progress", "not_accepted"]

class BuildFailure(BaseModel):
    reason: FailureReason
    attempt: int          # >= 1
    repairs: int          # >= 0
    source_sha256: str
    rung: Rung
    codes: list[str]
    detail: str
```

A failure is written only after a source exists and at least one rung has run, so every
field is a real observation. It is persisted as `build_failure.json`, never converted
into a `RunReport`.

### 3.5 The authoring DSL (`src/workflow/`)

The generated file imports:

```python
from contracts import NodeBudget, NodeResult, Plan
from workflow import END, Workflow

def build_workflow(plan: Plan) -> Workflow:
    workflow = Workflow(plan)
    first, second = plan.sequence
    draft = workflow.node(
        "draft", task_id=first, instructions="...",
        skills=("read_file", "write_file"),
        budget=NodeBudget(max_steps=20, max_input_tokens=80_000, max_output_tokens=8_000),
    )
    review = workflow.node(
        "review", task_id=second, instructions="...",
        skills=("read_file", "grep"),
        budget=NodeBudget(max_steps=10, max_input_tokens=40_000, max_output_tokens=4_000),
    )
    workflow.entry(draft)
    workflow.route(draft, [review])
    workflow.route(review, [draft, END], max_iterations=2, on_exhausted=END)
    return workflow
```

`node()` returns an opaque `NodeRef`. Route endpoints are `NodeRef` handles or the
constant `END`; a bare string other than `END` is rejected. `workflow.build()` compiles
the `GraphManifest` and runs the structural validator. `validate_manifest(manifest, plan)`
returns the same problems as diagnostics for a manifest loaded from disk.

Structural checks: unique node ids; one route per declared source; a declared entry;
every node routed; targets and fallbacks declared; every node reachable from the entry;
every node can reach `END`; every plan task covered by a node; and an exhausted route
must not fall back into its own cycle.

The **General envelope** is the set of skills a node may request:
`ls`, `read_file`, `write_file`, `edit_file`, `delete`, `glob`, `grep`, `execute`,
`search`, `fetch_url`, `run_query`. `execute` runs shell commands in the workspace and
`delete` removes files; both are available to a General node. Per-node `skills` are
declared and validated against this envelope but are not yet enforced per node: every
General instance receives the full default tool set.

Error codes are a stable `ErrorCode` enum (`E_ENTRYPOINT`, `E_TASK_UNKNOWN`,
`E_TASK_UNCOVERED`, `E_NODE_DUPLICATE`, `E_ROUTE_UNKNOWN`, `E_ROUTE_MISSING`,
`E_ROUTE_DUPLICATE`, `E_SKILL_DENIED`, `E_SCHEMA_INVALID`, `E_NO_ENTRY`, `E_UNREACHABLE`,
`E_DEAD_END`, `E_EXHAUSTED_LOOP`, `E_RUNTIME`, `E_TIMEOUT`, plus the ladder codes
`E_SYNTAX`, `E_SOURCE_TOO_LARGE`, `E_IMPORT_DENIED`, `E_COMPILE`, `E_ROUTING`,
`E_RECURSION` and `E_NOT_CHECKED`).

---

## 4. `RunReport` (dynamic graph → Judger) — **implemented**

Model in `src/contracts/run.py`.

```python
class RunReport(BaseModel):
    run_id: str
    attempt: int                    # >= 1
    outcome: Literal["completed", "failed"]
    summary: str
    trace: list[str] = []           # dynamic node ids in execution order
    node_outputs: dict[str, dict[str, Any]] = {}  # per-node structured results
```

`run_graph` returns a report for success and failure alike: a routing error, spent
recursion limit or node exception becomes `outcome="failed"` with the error in `summary`.
The static graph persists it to `run_reports` and the Judger reads it alongside the
persisted plan and artifacts.

### `RunResult` (MCP boundary) — **implemented**

`src/contracts/tools.py`; returned by the MCP `run` and `run_from_plan` tools.

```python
RunStatus = Literal["passed", "not_passed", "failed"]

class RunResult(BaseModel):
    run_id: str
    attempt: int
    status: RunStatus
    passed: bool
    summary: str
    error: str = ""
    plan: Plan | None
    manifest: GraphManifest | None
    failure: BuildFailure | None
    report: RunReport | None
    verdict: Verdict | None
    artifacts: list[str]            # names recorded in the store for the last attempt, sorted
```

`RunResult` is assembled from the last attempt's stored records. `artifacts` is a list
of names only; there is no directory field and no files are written to disk for it.

---

## 5. Agent tool signatures

### Builder tools (implemented)

`src/builder/tools.py` builds these seven LangChain tools bound to one `BuildSession`.
Each returns a JSON string and never raises into the agent loop.

```python
def read_plan() -> str: ...                 # the Plan as pretty JSON
def write_graph(source: str) -> str: ...    # store graph.py; first write is the draft, later writes are repairs
def check_graph(rung: str) -> str: ...      # run the ladder up to a rung; returns CheckResult JSON
def show_diagnostics(rung: str) -> str: ... # last stored CheckResult for a rung
def summarize_manifest() -> str: ...        # nodes, routes, uncovered tasks from the last compiled manifest
def accept_graph() -> str: ...              # persist source, manifest and checks after a passing dry run
def report_build_failure(reason: str) -> str: ...  # record a BuildFailure
```

`run_graph` (`src/builder/run.py`) executes a compiled manifest in the execute phase.
The Builder's `dry_run` rung uses deterministic scripted results (`FakeNodeFactory`),
never a real provider; the static graph's execute phase uses the real factory.

### Judger tools (implemented)

`src/judger/tools.py` builds these four LangChain tools bound to one `JudgerSession`.
Each returns a JSON string and never raises into the agent loop.

```python
def read_plan() -> str: ...                 # the Plan as pretty JSON
def list_artifacts() -> str: ...            # {"ok": true, "files": [...]} — names from SQLite
def read_artifact(name: str) -> str: ...    # content + truncation metadata; bare names only
def check_coverage(verdict_json: str) -> str: ...  # {"complete", "errors"} for a draft Verdict
```

Artifacts are read from the SQLite `artifacts` table for `(run_id, attempt)`; no
directory is involved. Return shapes:

- `list_artifacts`: `{"ok": true, "files": [...]}` — artifact names sorted ascending.
- `read_artifact`: success is
  `{"ok": true, "name": str, "content": str, "truncated": bool, "total_chars": int}`.
  Content is UTF-8 decoded (invalid bytes replaced) and truncated to 20,000 characters.
  Errors are `{"ok": false, "error": code, "detail": str, ...}` with
  `invalid_artifact_name` (empty, absolute, path separator, `.`/`..` or NUL) or
  `artifact_not_found` (adds `"available": [...]`).

The agent also gets `search` and `run_query` (the Judger's implementation is
`judger_run_query`, exposed under the model-facing name `run_query`); `fetch_url` and
`ask_human` are not in its set. This is the only agent whose `run_query` can read the
project store.

### Planner tools (implemented)

```python
def search(query: str, directory: str = ".") -> str: ...
def fetch_url(url: str) -> str: ...
def run_query(db_path: str, sql: str) -> str: ...  # read-only SQLite; workspace DBs only
def ask_human(question: str) -> str:   # langgraph interrupt
    ...
```

Plus the deepagents built-ins `ls`, `read_file`, `write_file`, `edit_file`, `glob`,
`grep`, and `execute`. The Planner restricts these with a custom `FilesystemMiddleware`
allowlist (`PLANNER_FILESYSTEM_TOOLS`) that omits `delete` only; `execute` is available
for read-only shell inspection, a constraint the system prompt enforces (not the tool
layer). The shared provider `HarnessProfile`, registered by `ensure_harness_profile()`
(`src/harness.py`), disables the general-purpose subagent and excludes no tools.
The Builder and Judger use the narrower `RESTRICTED_FILESYSTEM_TOOLS` allowlist, which
omits both `delete` and `execute`.

The shared `run_query` is a read-only SQLite tool for **application/workspace SQLite
files only**. It refuses the project store (`.stigmergy/stigmergy.db` or the `DB_PATH`
override) with `ERROR: the stigmergy database is available only to the Judger.`

Only the Judger can read the project store. It receives `judger_run_query`
(`src/tools.py`), exposed to the model under the same name `run_query`, which allows
read-only queries against the project store as well as workspace SQLite files. The
canonical schema/path guide is `DATABASE_GUIDE` (`src/storage/description.py`), appended
to the Judger system prompt only. Schema changes must update
`src/storage/description.py` so the guide stays in sync. The harness persists each
agent's structured result (plan and tasks, builder source/checks/manifest/failure,
`RunReport` including `node_outputs`, `Verdict`); agents do not write to the store and
only the Judger queries stored run history.

---

## 6. `Verdict` (Judger → static graph) — **implemented**

Model in `src/contracts/verdict.py`; it imports no framework.

```python
TaskStatus = Literal["done", "incomplete", "failed"]
DiscrepancyKind = Literal["incomplete", "acceptance_failed", "evidence_missing"]

class TaskVerdict(BaseModel):
    task_id: str
    status: TaskStatus
    evidence: list[str]
    detail: str

class Discrepancy(BaseModel):
    task_id: str
    kind: DiscrepancyKind
    detail: str

class Verdict(BaseModel):
    passed: bool
    summary: str
    per_task: list[TaskVerdict]
    discrepancies: list[Discrepancy]
```

Validation (pydantic; `ToolStrategy(Verdict)` feeds a rejected verdict back to the model):

- a `done` task must have non-empty `evidence` — a verdict without evidence is not
  evidence-based;
- `per_task` task ids are unique;
- `passed` may be true only when every `per_task.status == "done"` and `discrepancies` is
  empty. `passed = true` with anything else raises.

`JudgerSession.coverage_errors(verdict)` additionally checks that every plan task id
appears and no unknown id does; the `check_coverage` tool exposes it.

- `passed = true` → the static graph finalizes the run as `completed`.
- `passed = false` → the verdict is kept as feedback for the next attempt; the graph
  retries from its start phase (`attempt += 1`) while under `BUILD_MAX_ATTEMPTS`, else
  finalizes the run as `failed`.

---

## 7. SQLite schema — **implemented**

Implemented in `src/storage/sqlite.py` as `SQLiteStore` behind the `Store` protocol
(`src/storage/store.py`). The database path is `DB_PATH` (default
`.stigmergy/stigmergy.db`, relative paths resolved under `workspace_root()`).
`SCHEMA_VERSION = 1` is recorded in `PRAGMA user_version`; opening a database with a
newer version raises `StorageError`. `PRAGMA foreign_keys = ON` enforces the cascades
below; file databases also use WAL, `busy_timeout = 5000` and `synchronous = NORMAL`.
There is no `graph_specs` table and no `GraphSpec`.

```sql
CREATE TABLE runs (
  run_id     TEXT PRIMARY KEY,
  goal       TEXT NOT NULL,
  status     TEXT NOT NULL DEFAULT 'running'
             CHECK (status IN ('running', 'completed', 'failed')),
  reason     TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  finished_at TEXT
);

CREATE TABLE attempts (
  run_id      TEXT NOT NULL,
  attempt     INTEGER NOT NULL CHECK (attempt >= 1),
  status      TEXT NOT NULL DEFAULT 'running'
              CHECK (status IN ('running','planned','built','build_failed',
                                'executed','passed','rejected','failed')),
  reason      TEXT NOT NULL DEFAULT '',
  started_at  TEXT NOT NULL,
  finished_at TEXT,
  PRIMARY KEY (run_id, attempt),
  FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE TABLE plans (
  plan_id       INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id        TEXT NOT NULL,
  attempt       INTEGER NOT NULL,
  description   TEXT NOT NULL,
  sequence_json TEXT NOT NULL,
  created_at    TEXT NOT NULL,
  UNIQUE (run_id, attempt),
  FOREIGN KEY (run_id, attempt) REFERENCES attempts(run_id, attempt) ON DELETE CASCADE
);

CREATE TABLE tasks (
  task_id             INTEGER PRIMARY KEY AUTOINCREMENT,
  plan_id             INTEGER NOT NULL,
  task_key            TEXT NOT NULL,               -- Plan task id, e.g. "1"
  position            INTEGER NOT NULL,
  description         TEXT NOT NULL,
  relevant_files_json TEXT NOT NULL,
  tools_json          TEXT NOT NULL,
  status              TEXT CHECK (status IN ('done', 'incomplete', 'failed')),
  UNIQUE (plan_id, task_key),
  FOREIGN KEY (plan_id) REFERENCES plans(plan_id) ON DELETE CASCADE
);

CREATE TABLE graph_sources (
  run_id     TEXT NOT NULL,
  attempt    INTEGER NOT NULL,
  source     TEXT NOT NULL,
  sha256     TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (run_id, attempt),
  FOREIGN KEY (run_id, attempt) REFERENCES attempts(run_id, attempt) ON DELETE CASCADE
);

CREATE TABLE check_results (
  check_id     INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id       TEXT NOT NULL,
  attempt      INTEGER NOT NULL,
  seq          INTEGER NOT NULL,
  rung         TEXT NOT NULL,
  ok           INTEGER NOT NULL CHECK (ok IN (0, 1)),
  payload_json TEXT NOT NULL,
  created_at   TEXT NOT NULL,
  UNIQUE (run_id, attempt, seq),
  FOREIGN KEY (run_id, attempt) REFERENCES attempts(run_id, attempt) ON DELETE CASCADE
);

CREATE TABLE graph_manifests (
  manifest_id     INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id          TEXT NOT NULL,
  attempt         INTEGER NOT NULL,
  manifest_json   TEXT NOT NULL,
  manifest_sha256 TEXT NOT NULL,
  created_at      TEXT NOT NULL,
  UNIQUE (run_id, attempt),
  FOREIGN KEY (run_id, attempt) REFERENCES attempts(run_id, attempt) ON DELETE CASCADE
);

CREATE TABLE build_failures (
  failure_id   INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id       TEXT NOT NULL,
  attempt      INTEGER NOT NULL,
  reason       TEXT NOT NULL,
  failure_json TEXT NOT NULL,
  created_at   TEXT NOT NULL,
  UNIQUE (run_id, attempt),
  FOREIGN KEY (run_id, attempt) REFERENCES attempts(run_id, attempt) ON DELETE CASCADE
);

CREATE TABLE run_reports (
  report_id   INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id      TEXT NOT NULL,
  attempt     INTEGER NOT NULL,
  outcome     TEXT NOT NULL,
  summary     TEXT NOT NULL,
  report_json TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  UNIQUE (run_id, attempt),
  FOREIGN KEY (run_id, attempt) REFERENCES attempts(run_id, attempt) ON DELETE CASCADE
);

CREATE TABLE verdicts (
  verdict_id  INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id      TEXT NOT NULL,
  attempt     INTEGER NOT NULL,
  passed      INTEGER NOT NULL CHECK (passed IN (0, 1)),
  summary     TEXT NOT NULL,
  verdict_json TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  UNIQUE (run_id, attempt),
  FOREIGN KEY (run_id, attempt) REFERENCES attempts(run_id, attempt) ON DELETE CASCADE
);

CREATE TABLE artifacts (
  artifact_id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id      TEXT NOT NULL,
  attempt     INTEGER NOT NULL,
  name        TEXT NOT NULL,
  kind        TEXT NOT NULL DEFAULT 'file',
  media_type  TEXT NOT NULL DEFAULT 'application/octet-stream',
  content     BLOB NOT NULL,
  sha256      TEXT NOT NULL,
  size_bytes  INTEGER NOT NULL CHECK (size_bytes >= 0),
  created_at  TEXT NOT NULL,
  UNIQUE (run_id, attempt, name),
  FOREIGN KEY (run_id, attempt) REFERENCES attempts(run_id, attempt) ON DELETE CASCADE
);
```

Key points:

- Every per-attempt record is keyed `(run_id, attempt)`; `attempt` is 1-based.
- `tasks.status` stays `NULL` until a saved `Verdict` sets `done` / `incomplete` /
  `failed`.
- Saves are idempotent upserts. `save_plan` replaces the plan's task rows;
  `save_checks` replaces the attempt's check rows. Each `save_*` for a canonical
  record also mirrors its JSON (or source) into `artifacts`.
- Artifact names are bare filenames; the seven canonical names (`plan.json`,
  `graph.py`, `checks.json`, `manifest.json`, `build_failure.json`, `report.json`,
  `verdict.json`) are rejected by `save_artifact`.

See `components/storage.md` for lifecycle and status transitions.

---

## 8. Static-graph contract — **implemented**

`src/graph/static.py` builds one LangGraph from injected collaborators
(`StaticDeps`). `build_static_graph(start_phase="plan" | "build")` selects the entry
phase; `run_goal` starts at `plan`, `run_from_plan` starts at `build`.

```text
entry: plan (or build)
plan ──▶ build ──▶ execute ──▶ judge
  │        │                    │
  └────────┴────▶ retry ◀───────┘   (on error or failed verdict, attempt < BUILD_MAX_ATTEMPTS)
                │
                ▼
             finalize ──▶ END

judge ──(passed)──▶ finalize
```

- `plan` calls `start_run`/`start_attempt` before planning and saves the plan.
- `build` creates the run/attempt if absent (build-start), saves the plan, runs the
  Builder against an ephemeral temporary workspace, and persists source, manifest
  and checks on acceptance.
- `execute` runs `run_graph`, saves the `RunReport`, and sets the attempt status.
- `judge` saves the `Verdict` and sets the attempt status.
- `retry` increments `attempt` and returns to the entry phase; the prior error or
  verdict remains in state as feedback.
- `finalize` runs on every terminal branch: `finish_attempt` then `finish_run`.

State carried between nodes (`StaticState`, all keys optional except as seeded):

```python
class StaticState(TypedDict, total=False):
    goal: str
    context: str
    attempt: int
    run_id: str
    plan: dict
    manifest: dict
    report: dict
    verdict: dict
    error: str
```

The graph is compiled without a checkpointer. `run_id` is taken from a configured
thread id when supplied, otherwise minted once by `initial_state` /
`initial_state_from_plan` and held stable across retries.

---

## 9. Model / provider configuration (implemented)

- **Planner model:** `init_chat_model(st.planner_model, api_key=st.API_KEY)` where
  `st.planner_model = f"{st.API_PROVIDER}:{st.PLANNER_MODEL}"`.
- **General model:** `st.general_model = f"{st.API_PROVIDER}:{st.GENERAL_MODEL}"`.
- **Builder model:** `st.builder_model = f"{st.API_PROVIDER}:{st.BUILDER_MODEL}"`. It
  writes `graph.py`, so it is expected to be a stronger model.
- **Judger model:** `st.judger_model = f"{st.API_PROVIDER}:{st.JUDGER_MODEL}"`.
- **Provider:** `API_PROVIDER`; model ids are `<provider>:<model>`.
- **Settings:** `src/config/settings.py` (`pydantic-settings`, `.env` at the repo root).
  `PLANNER_MODEL`, `GENERAL_MODEL`, `BUILDER_MODEL`, `JUDGER_MODEL`, `API_PROVIDER` and
  `API_KEY` are required. Build settings: `BUILD_MAX_REPAIRS=5`,
  `BUILD_MAX_ATTEMPTS=3` (the per-run attempt cap in the static graph),
  `SANDBOX_TIMEOUT_S=20.0`, `GRAPH_RECURSION_LIMIT=30`. Storage: `DB_PATH` (default
  `.stigmergy/stigmergy.db`), `WORKSPACE_ROOT` (default current directory).
- **Checkpointer:** `MemorySaver` on the agent graphs; the static graph is compiled
  without a checkpointer.
- **Planner tool set:** built-ins + `search`, `fetch_url`, `run_query` (workspace SQLite
  only; refuses the project store), `ask_human`.
- **Builder tool set:** the seven tools in §5; deepagents' filesystem tools remain for
  reading the project.
- **Judger tool set:** the four tools in §5 plus `search` and `run_query`
  (`judger_run_query`, exposed as `run_query`; the only one allowed to read the project
  store); its `ToolStrategy(Verdict)` makes the final answer the typed verdict.

---

## 10. Cross-references

- Agent deep dives: `docs/components/*.md`.
- Why these contracts: `docs/contracts/decisions.md`.
- System overview: `docs/ARCHITECTURE.md`.
- Glossary: `docs/CONCEPTS.md`.
