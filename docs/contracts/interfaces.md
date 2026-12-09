# Interfaces — stigmergy (Target)

**Document type:** The **stable, cross-agent surfaces**: the typed artifacts the agents
exchange, the tool signatures they call, the static-graph contract, and the SQLite schema.
Internal helpers belong in the relevant `components/*.md`.

**Status:** Target. Nothing here is in code yet except the planner's tool set and model
config, which are noted as **implemented**. Everything is **(planned)** otherwise.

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

Example: see `components/planner.md`.

---

## 3. `GraphSpec` and `Budget` (Builder → sandbox)

```python
class Budget(BaseModel):
    max_steps: int
    max_input_tokens: int
    max_output_tokens: int

class NodeSpec(BaseModel):
    id: str
    agent: str = "general"          # a General variant (general/implement/tester/...)
    task_id: str | None
    skills: list[str]               # subset of the General envelope
    instructions: str

class EdgeSpec(BaseModel):
    src: str
    dst: str

class ConditionalEdgeSpec(BaseModel):
    src: str
    router: str                     # name of the routing predicate
    on_true: str                    # node id or "END"
    on_false: str                   # node id or "END"

class GraphSpec(BaseModel):
    entry: str
    nodes: list[NodeSpec]
    edges: list[EdgeSpec]
    conditional_edges: list[ConditionalEdgeSpec] = []
    budget: Budget
```

- **`conditional_edges`** express **loops**. `on_false: "implement_1"` plus
  `on_true: "END"` is the canonical "test failed → retry implementation" loop.
- `NodeSpec.skills` must be a subset of the General template envelope
  (`components/general-agent.md`); the sandbox rejects an out-of-envelope skill.
- The spec is **declarative**; the Builder compiles it to a LangGraph and the sandbox
  runs it.

---

## 4. `RunReport` (dynamic graph → Judger)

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

`RunReport` is produced by the dynamic graph's final node and persisted to `runs_report`.
The Judger reads it and re-checks each entry against the persisted tasks.

---

## 5. Agent tool signatures

### Builder tools (planned)

```python
def create_graph(spec: GraphSpec) -> GraphSpec: ...
def estimate_budget(plan: Plan) -> Budget: ...
def run_graph(spec: GraphSpec, budget: Budget) -> RunReport: ...
def inspect_sandbox(run_id: str) -> SandboxView: ...
```

### Judger tools (planned)

```python
def load_tasks(run_id: str) -> list[TaskRecord]: ...
def load_run_report(run_id: str) -> RunReport: ...
def read_artifact(path: str) -> str: ...
```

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

## 6. `Verdict` (Judger → static graph)

```python
class Discrepancy(BaseModel):
    task_id: str | None
    kind: Literal["incomplete", "acceptance_failed", "condition_failed", "evidence_missing"]
    detail: str

class Verdict(BaseModel):
    passed: bool
    discrepancies: list[Discrepancy] = []
    summary: str
```

- `passed = true` → the static graph ends with the `RunReport` as the run's result.
- `passed = false` → the verdict is fed back into `planner_builder`, `attempt += 1`.

---

## 7. SQLite schema (planned)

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

CREATE TABLE graph_specs (
  spec_id    TEXT PRIMARY KEY,
  run_id     TEXT NOT NULL REFERENCES runs(run_id),
  attempt    INTEGER NOT NULL,
  spec_json  TEXT NOT NULL,
  created_at TEXT NOT NULL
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

## 8. Static-graph contract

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
    graph_spec: GraphSpec | None
    run_report: RunReport | None
    verdict: Verdict | None
```

`judger` consumes `run_report` + the persisted tasks; `planner_builder` consumes `goal`
and (on loop) `verdict`.

---

## 9. Model / provider configuration (implemented)

- **Planner model:** `init_chat_model(st.planner_model, api_key=st.API_KEY)` where
  `st.planner_model = f"{st.API_PROVIDER}:{st.PLANNER_MODEL}"`.
- **Provider:** `API_PROVIDER` (default `openrouter`); model example
  `openrouter:z-ai/glm-5.2`.
- **Settings:** `src/settings.py` (`pydantic-settings`, `.env` at the repo root).
- **Checkpointer:** `MemorySaver`; any graph invocation needs
  `config={"configurable": {"thread_id": ...}}`.
- **Planner tool set:** built-ins + `search`, `fetch_url`, `run_query`, `ask_human`.

The Builder/Judger/General models are **(planned)**; they may reuse the same provider
configuration or a separate one.

---

## 10. Cross-references

- Agent deep dives: `docs/components/*.md`.
- Why these contracts: `docs/contracts/decisions.md`.
- System overview: `docs/ARCHITECTURE.md`.
- Glossary: `docs/CONCEPTS.md`.
