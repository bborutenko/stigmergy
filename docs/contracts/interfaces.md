# Interfaces — stigmergy (Target)

**Document type:** The **stable, cross-agent surfaces**: the typed artifacts the agents
exchange, the tool signatures they call, the static-graph contract, and the SQLite schema.
Internal helpers belong in the relevant `components/*.md`.

**Status:** `Plan`/`Task`, the dynamic-graph contracts, the BuildFailure record, the
Builder tools and the Judger `Verdict` are **implemented** (`src/contracts/`,
`src/workflow/`, `src/builder/`, `src/judger/`). `RunReport`, the static-graph contract
and the SQLite schema are **(planned)** and labelled as such.

> **Reference conventions.** Types are given as Python/Pydantic-shaped schemas; JSON
> examples are illustrative. Status/field names are exact and are reused by the component
> docs. `(planned)` marks an artifact not yet in code.

---

## 1. Conventions

- All artifacts are **Pydantic models** at the boundary and **JSON** on the wire and in
  SQLite (`*_json` columns).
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
`ls`, `read_file`, `write_file`, `edit_file`, `glob`, `grep`, `search`, `fetch_url`,
`run_query`. `execute` and `delete` are excluded.

Error codes are a stable `ErrorCode` enum (`E_ENTRYPOINT`, `E_TASK_UNKNOWN`,
`E_TASK_UNCOVERED`, `E_NODE_DUPLICATE`, `E_ROUTE_UNKNOWN`, `E_ROUTE_MISSING`,
`E_ROUTE_DUPLICATE`, `E_SKILL_DENIED`, `E_SCHEMA_INVALID`, `E_NO_ENTRY`, `E_UNREACHABLE`,
`E_DEAD_END`, `E_EXHAUSTED_LOOP`, `E_RUNTIME`, `E_TIMEOUT`, plus the ladder codes
`E_SYNTAX`, `E_SOURCE_TOO_LARGE`, `E_IMPORT_DENIED`, `E_COMPILE`, `E_ROUTING`,
`E_RECURSION` and `E_NOT_CHECKED`).

---

## 4. `RunReport` (dynamic graph → Judger) — **planned**

Not implemented: there is no dynamic-graph execution yet, so nothing produces a
`RunReport`.

```python
class RunReport(BaseModel):
    run_id: str
    outcome: Literal["completed", "failed"]
    summary: str
    per_task: list[TaskOutcome]
    metrics: RunMetrics
    artifacts: list[str]            # paths relative to the run root

class TaskOutcome(BaseModel):
    task_id: str
    status: Literal["done", "failed", "not_attempted"]
    evidence: str                   # what proves it (test output, diff, file path)

class RunMetrics(BaseModel):
    steps_used: int
    input_tokens_used: int
    output_tokens_used: int
```

When dynamic-graph execution exists, `RunReport` will be produced by the graph's final
node and persisted to `runs_report`. The Judger will read it and re-check each entry
against the persisted tasks.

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

`run_graph` is **not** available: executing a compiled manifest is deferred. The dry run
uses deterministic scripted results (`FakeNodeFactory`), never a real provider.

### Judger tools (implemented)

`src/judger/tools.py` builds these four LangChain tools bound to one `JudgerSession`.
Each returns a JSON string and never raises into the agent loop.

```python
def read_plan() -> str: ...                 # the Plan as pretty JSON
def list_artifacts() -> str: ...            # {"directory", "files"} for the attempt
def read_artifact(name: str) -> str: ...    # {"content", "truncated", "total_chars"}; bare names only
def check_coverage(verdict_json: str) -> str: ...  # {"complete", "errors"} for a draft Verdict
```

`read_artifact` rejects absolute paths, path separators and `..`, and truncates content at
20000 characters. The agent also gets `search` and `run_query`; `fetch_url` and
`ask_human` are not in its set.

### Planner tools (implemented)

```python
def search(query: str, directory: str = ".") -> str: ...
def fetch_url(url: str) -> str: ...
def run_query(db_path: str, sql: str) -> str: ...
def ask_human(question: str) -> str:   # langgraph interrupt
    ...
```

Plus the deepagents built-ins `ls`, `read_file`, `write_file`, `edit_file`, `glob`,
`grep` (with `delete`, `execute` and the general-purpose subagent excluded by the
`HarnessProfile`).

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

- `passed = true` → the static graph ends with the run's result as the final result.
- `passed = false` → the verdict is fed back into `planner_builder`, `attempt += 1`.

---

## 7. SQLite schema (planned)

**Planned.** No SQLite store exists. Build attempts currently write files through
`src/storage/artifacts.py`:

```text
.stigmergy/runs/<run_id>/attempt_<n>/
  plan.json            # the Plan the attempt was built from
  graph.py             # the authored source
  checks.json          # every CheckResult, in order
  manifest.json        # the accepted GraphManifest
  build_failure.json   # present only when the attempt failed
  workspace/           # the sandbox working directory for the attempt
```

There is no `graph_specs` table and no `GraphSpec`: the compiled artifact is
`manifest.json`. `ArtifactStore` is the seam a SQLite store would replace.

```sql
CREATE TABLE runs (
  run_id      TEXT PRIMARY KEY,
  goal        TEXT NOT NULL,
  status      TEXT NOT NULL DEFAULT 'running',   -- running|passed|failed|budget_exceeded
  reason      TEXT,
  created_at  TEXT NOT NULL,
  finished_at TEXT
);

CREATE TABLE plans (
  plan_id          TEXT PRIMARY KEY,
  run_id           TEXT NOT NULL REFERENCES runs(run_id),
  attempt          INTEGER NOT NULL,
  description_json TEXT NOT NULL,
  sequence_json    TEXT NOT NULL,
  created_at       TEXT NOT NULL
);

CREATE TABLE tasks (
  task_id            TEXT PRIMARY KEY,
  run_id             TEXT NOT NULL REFERENCES runs(run_id),
  plan_id            TEXT NOT NULL REFERENCES plans(plan_id),
  task_key           TEXT NOT NULL,               -- Plan task id, e.g. "1"
  description        TEXT NOT NULL,
  relevant_files_json TEXT NOT NULL DEFAULT '[]',
  tools_json         TEXT NOT NULL DEFAULT '[]',
  status             TEXT NOT NULL DEFAULT 'pending', -- pending|done|failed
  created_at         TEXT NOT NULL,
  UNIQUE (run_id, task_key)
);

CREATE TABLE graph_manifests (
  manifest_id   TEXT PRIMARY KEY,
  run_id        TEXT NOT NULL REFERENCES runs(run_id),
  attempt       INTEGER NOT NULL,
  manifest_json TEXT NOT NULL,
  created_at    TEXT NOT NULL
);

CREATE TABLE runs_report (
  report_id          TEXT PRIMARY KEY,
  run_id             TEXT NOT NULL REFERENCES runs(run_id),
  report_json        TEXT NOT NULL,
  steps_used         INTEGER NOT NULL,
  input_tokens_used  INTEGER NOT NULL,
  output_tokens_used INTEGER NOT NULL,
  created_at         TEXT NOT NULL
);

CREATE TABLE verdicts (
  verdict_id        TEXT PRIMARY KEY,
  run_id            TEXT NOT NULL REFERENCES runs(run_id),
  attempt           INTEGER NOT NULL,
  passed            INTEGER NOT NULL,
  discrepancies_json TEXT NOT NULL DEFAULT '[]',
  summary           TEXT NOT NULL,
  created_at        TEXT NOT NULL
);

CREATE TABLE artifacts (
  artifact_id TEXT PRIMARY KEY,
  run_id      TEXT NOT NULL REFERENCES runs(run_id),
  path        TEXT NOT NULL,                      -- relative to the run root
  kind        TEXT NOT NULL,
  created_at  TEXT NOT NULL
);
```

See `components/storage.md` for lifecycle and status transitions.

---

## 8. Static-graph contract — **planned**

Not implemented. There is no static orchestrating graph yet.

The static graph is one LangGraph with two nodes and one loop edge:

```text
entry: planner_builder
planner_builder ──▶ judger
judger ──(Verdict.passed == true)──▶ END
judger ──(Verdict.passed == false)─▶ planner_builder   (attempt += 1)

terminal errors (not routed to judger):
  planner failed / builder failed / budget_exceeded → END with runs.status=failed
```

State carried between the nodes (shape, not final field names):

```python
class StaticState(TypedDict):
    run_id: str
    goal: str
    attempt: int
    plan: Plan | None
    graph_manifest: GraphManifest | None
    run_report: RunReport | None
    verdict: Verdict | None
```

`judger` consumes `run_report` + the persisted tasks; `planner_builder` consumes `goal`
and (on loop) `verdict`.

---

## 9. Model / provider configuration (implemented)

- **Planner model:** `init_chat_model(st.planner_model, api_key=st.API_KEY)` where
  `st.planner_model = f"{st.API_PROVIDER}:{st.PLANNER_MODEL}"`.
- **General model:** `st.general_model = f"{st.API_PROVIDER}:{st.GENERAL_MODEL}"`.
- **Builder model:** `st.builder_model = f"{st.API_PROVIDER}:{st.BUILDER_MODEL}"`. It
  writes `graph.py`, so it is expected to be a stronger model.
- **Judger model:** `st.judger_model = f"{st.API_PROVIDER}:{st.JUDGER_MODEL}"`.
- **Provider:** `API_PROVIDER`; model ids are `<provider>:<model>`.
- **Settings:** `src/settings.py` (`pydantic-settings`, `.env` at the repo root).
  `PLANNER_MODEL`, `GENERAL_MODEL`, `BUILDER_MODEL`, `JUDGER_MODEL`, `API_PROVIDER` and
  `API_KEY` are required. Build settings: `BUILD_MAX_REPAIRS=5`, `BUILD_MAX_ATTEMPTS=3`
  (read but not yet consumed — the static graph is planned), `SANDBOX_TIMEOUT_S=20.0`.
- **Checkpointer:** `MemorySaver`; any graph invocation needs
  `config={"configurable": {"thread_id": ...}}`.
- **Planner tool set:** built-ins + `search`, `fetch_url`, `run_query`, `ask_human`.
- **Builder tool set:** the seven tools in §5; deepagents' filesystem tools remain for
  reading the project.
- **Judger tool set:** the four tools in §5 plus `search` and `run_query`; its
  `ToolStrategy(Verdict)` makes the final answer the typed verdict.

---

## 10. Cross-references

- Agent deep dives: `docs/components/*.md`.
- Why these contracts: `docs/contracts/decisions.md`.
- System overview: `docs/ARCHITECTURE.md`.
- Glossary: `docs/CONCEPTS.md`.
