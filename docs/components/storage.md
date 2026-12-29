# Storage

> Path: **`src/storage/`** · SQLite store implemented

**Status:** `SQLiteStore` (`src/storage/sqlite.py`) is the sole persistent store. It
implements the `Store` protocol (`src/storage/store.py`) and persists runs, attempts,
plans, tasks, graph sources, check results, graph manifests, build failures, run
reports, verdicts and artifacts. There is no file-based artifact store and no
per-run artifact directory.

---

## Database

The database is a single local SQLite file.

- **Location:** `workspace.db_path()` reads `DB_PATH` (default
  `.stigmergy/stigmergy.db`) and resolves a relative path under `workspace_root()`.
  An absolute `DB_PATH` is used as given. Missing parent directories are created
  when the store opens a file database.
- **One connection:** `SQLiteStore` owns one `sqlite3` connection
  (`check_same_thread=False`) guarded by a re-entrant lock, so the store is safe
  to share across threads. `:memory:` is supported for tests and creates no file.
- **Connection settings:** `PRAGMA foreign_keys = ON`, `busy_timeout = 5000`,
  `synchronous = NORMAL`, and `journal_mode = WAL` for file databases. Foreign-key
  violations are raised as `StorageError`.
- **Schema version:** `PRAGMA user_version` holds `SCHEMA_VERSION` (currently `1`).
  Opening a database whose version is newer than the running code raises
  `StorageError`; a version-0 database is created in one transaction and stamped
  with version `1`. There is no separate migration runner yet.
- **Errors:** `StorageError` covers store failures; `RecordNotFound` (a
  `StorageError`) is raised when a named record is absent on an operation that
  updates or requires one. `close()` is idempotent, and any operation after close
  raises `StorageError`.

---

## Schema

The full DDL is in [`contracts/interfaces.md`](../contracts/interfaces.md) §7. Tables:

| Table | Holds |
|---|---|
| `runs` | One row per run: `run_id`, `goal`, `status`, `reason`, timestamps |
| `attempts` | One row per `(run_id, attempt)`: `status`, `reason`, timestamps |
| `plans` | The `Plan` for an attempt (`description`, `sequence_json`), unique per `(run_id, attempt)` |
| `tasks` | One row per plan task, keyed `(plan_id, task_key)` with `position`, `relevant_files_json`, `tools_json`, and `status` |
| `graph_sources` | The authored `graph.py` source and its SHA-256, one per `(run_id, attempt)` |
| `check_results` | Every `CheckResult` in order (`seq`, `rung`, `ok`, `payload_json`) for an attempt |
| `graph_manifests` | The accepted `GraphManifest` JSON and its SHA-256, one per `(run_id, attempt)` |
| `build_failures` | The `BuildFailure` for an attempt, at most one per `(run_id, attempt)` |
| `run_reports` | The `RunReport` for an attempt, at most one per `(run_id, attempt)` |
| `verdicts` | The `Verdict` for an attempt, at most one per `(run_id, attempt)` |
| `artifacts` | Metadata and **content BLOB** for every artifact, unique per `(run_id, attempt, name)` |

Notes:

- All records are keyed by `run_id` and `attempt`. Child rows reference
  `attempts(run_id, attempt)` with `ON DELETE CASCADE`; `plans` cascade to `tasks`.
- Saves are idempotent upserts: saving the same plan, source, manifest, failure,
  report, verdict or artifact again replaces the previous row. `save_checks`
  replaces the whole check-result set for that attempt. A save that replaces a
  canonical record also replaces its mirrored artifact.
- `tasks.status` is `NULL` until a verdict is saved, then one of `done`,
  `incomplete`, `failed` from the `Verdict`.
- Only the `GraphManifest` data is stored; the compiled LangGraph object is never
  persisted. There is no `graph_specs` table and no `GraphSpec`.
- Timestamps are ISO-8601 UTC strings.

---

## Lifecycle and statuses

A run's status is one of `running`, `completed`, `failed`. An attempt's status is
one of `running`, `planned`, `built`, `build_failed`, `executed`, `passed`,
`rejected`, `failed`. `build_failed`, `passed`, `rejected` and `failed` are
terminal attempt statuses.

1. **Plan phase** — `start_run(run_id, goal)` then `start_attempt(run_id, attempt)`
   are called before planning. `start_run` is an upsert that updates `goal` but
   leaves an existing run's status and timestamps alone; `start_attempt` resets the
   attempt to `running` with empty `reason` and no `finished_at`. On success the
   plan is saved and the attempt becomes `planned`. A planner error calls
   `record_attempt_error`, setting the attempt to `failed`.
2. **Build phase** — if no attempt row exists (`run_from_plan` starts at build), the
   node creates the run and attempt first. The plan is saved; the Builder's
   `write_graph` saves the source and first writes the plan, and `accept_graph`
   saves the source, manifest and check results. An accepted graph sets the attempt
   to `built`; an exception or an unaccepted attempt sets `build_failed` and
   records a `BuildFailure`.
3. **Execute phase** — `run_graph` produces a `RunReport`, which is saved. Outcome
   `completed` sets the attempt to `executed`; `failed` sets it to `failed` with
   the report summary as reason.
4. **Judge phase** — the `Verdict` is saved (which also writes each task's status),
   then the attempt becomes `passed` or `rejected`; a judger exception sets
   `failed`.
5. **Retry** — when the verdict failed or a phase errored and
   `attempt < BUILD_MAX_ATTEMPTS`, the graph increments `attempt` and loops back
   to its start phase. Previous attempt rows stay intact; the previous error or
   verdict remains in graph state as feedback.
6. **Finalize** — every terminal branch stamps the attempt (`finish_attempt`, which
   keeps its status and sets `reason` and `finished_at`) and finishes the run
   (`finish_run` sets `completed` only when the verdict passed and there is no
   error, otherwise `failed`). `finish_run` accepts only `completed` or `failed`.

`run_from_plan` begins at the build phase; all other runs begin at plan.

---

## Artifacts

Artifacts are rows in `artifacts`, keyed by `(run_id, attempt, name)`. Content is
stored in SQLite as a BLOB, with `sha256` and `size_bytes` recorded alongside
`kind` and `media_type`.

Canonical records are mirrored automatically when saved — these names cannot be
written through `save_artifact` (it raises `ValueError`):

| Artifact name | Written when | `kind` | `media_type` |
|---|---|---|---|
| `plan.json` | `save_plan` | `plan` | `application/json` |
| `graph.py` | `save_source` | `source` | `text/x-python` |
| `checks.json` | `save_checks` | `checks` | `application/json` |
| `manifest.json` | `save_manifest` | `manifest` | `application/json` |
| `build_failure.json` | `save_failure` | `build_failure` | `application/json` |
| `report.json` | `save_report` | `report` | `application/json` |
| `verdict.json` | `save_verdict` | `verdict` | `application/json` |

- JSON mirrors are pretty-printed with `model_dump_json(indent=2)`; `checks.json`
  is a JSON array of `CheckResult` objects.
- `save_artifact(run_id, attempt, name, content, *, kind="file",
  media_type="application/octet-stream")` stores bytes (`bytes`, `bytearray`,
  `memoryview`) or `str` (encoded UTF-8), returns an `ArtifactInfo`, and upserts by
  `(run_id, attempt, name)`.
- `name` must be a bare filename: empty, absolute, `.`/`..`, path separators and NUL
  are rejected. The same validation applies to `run_id`.
- `list_artifacts(run_id, attempt)` returns `ArtifactInfo` records (`name`, `kind`,
  `media_type`, `size_bytes`, `sha256`, `created_at`) sorted by name, without
  content.
- `read_artifact(run_id, attempt, name)` returns an `ArtifactRecord` with the bytes
  content; a missing artifact raises `RecordNotFound`.

The Judger reads artifacts through this API; it never touches a directory. See
[`judger.md`](./judger.md).

### Agents writing to the store

Agents do **not** write to the database. The harness persists each agent's structured
result on its behalf: the static graph saves the Planner's `Plan` and tasks, the
Builder's source, check results, `GraphManifest` and `BuildFailure`, the `RunReport`
(including every dynamic node's structured result in `node_outputs`), and the Judger's
`Verdict`. Agents other than the Judger do not query stored run history.

### Agents reading the store

Only the **Judger** can query the stigmergy project store directly. Its `run_query`
implementation is `judger_run_query` in `src/tools.py`; it is exposed to the model under
the same name, `run_query`, and opens the store read-only.

The shared `run_query(db_path, sql)` tool (`src/tools.py`) used by the Planner and
General agents is for application and workspace SQLite files only. It resolves the path
under the workspace root, opens the file read-only, returns up to 100 rows, and refuses
the project store path (`.stigmergy/stigmergy.db` or the `DB_PATH` override) with:

```text
ERROR: the stigmergy database is available only to the Judger.
```

The canonical agent-facing guide is `DATABASE_GUIDE` in `src/storage/description.py`
(re-exported from `src/storage/__init__.py`). It documents the database path, the
`(run_id, attempt)` keying, all 11 table schemas, JSON columns, BLOB artifact reads via
`CAST(content AS TEXT)`, canonical artifact names, and example `SELECT`s. It is appended
once to the **Judger** system prompt only (`src/judger/prompts.py`); the Planner and
General prompts describe `run_query` generically for workspace databases. The Judger's
`run_query` description also points at the guide.

When the schema changes in `src/storage/sqlite.py`, update `DATABASE_GUIDE` in
`src/storage/description.py` in the same change so the prompt and the DDL stay in sync.

---

## Ephemeral scratch workspace

The Builder's verification ladder runs against a temporary directory, not a
persisted run directory. For each build attempt the static graph creates a
`tempfile.TemporaryDirectory` (`stigmergy-<run_id>-<attempt>-…`) and passes it to
`BuildSession` as `workspace`. The sandbox writes `graph.py`, `plan.json`,
`result.json` and a `tmp/` directory inside it. The directory is deleted when the
attempt finishes. Nothing is written to `.stigmergy/runs/`.

Older versions of the code wrote attempt files under `.stigmergy/runs/`. Those
files are not imported and are not deleted; existing directories are simply
ignored.

---

## Store API

`src/storage/__init__.py` exports the protocol and implementation:
`Store`, `SQLiteStore`, `SCHEMA_VERSION`, `StorageError`, `RecordNotFound`,
`StoredRun`, `StoredAttempt`, `ArtifactInfo`, `ArtifactRecord`.

The `Store` protocol covers:

- lifecycle: `start_run`, `start_attempt`, `set_attempt_status`,
  `record_attempt_error`, `finish_attempt`, `finish_run`;
- queries: `get_run`, `get_goal`, `get_attempt`, `list_attempts`;
- records: `save_plan`/`load_plan`, `save_source`/`load_source`,
  `save_checks`/`load_checks`, `save_manifest`/`load_manifest`,
  `save_failure`/`load_failure`, `save_report`/`load_report`,
  `save_verdict`/`load_verdict`/`list_verdicts`;
- artifacts: `save_artifact`, `list_artifacts`, `read_artifact`.

`default_deps()` in `src/graph/deps.py` opens `SQLiteStore(db_path())`; tests inject
an in-memory store.

---

## Why persist tasks before the Builder runs

This is the load-bearing decision (`ADR-2`):

- the Judger validates against **what was planned**, not against what the Builder
  claims;
- a run is **auditable** after the fact — the plan it was judged on is stored;
- a **loop-back** retains every earlier attempt's plan, manifest, report and
  verdict under its own `attempt` number.

---

## Cross-references

- Full SQL schema: [`contracts/interfaces.md`](../contracts/interfaces.md) §7.
- Producers/consumers: [`planner.md`](./planner.md), [`builder.md`](./builder.md),
  [`judger.md`](./judger.md).
- Decisions: [`contracts/decisions.md`](../contracts/decisions.md) `ADR-2`,
  `ADR-9`, `ADR-11`.
