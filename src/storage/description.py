"""Agent-facing description of the project's SQLite store.

``DATABASE_GUIDE`` is appended to the Judger's system prompt only; the Planner and
General prompts describe ``run_query`` generically for workspace databases. Column names and status values mirror the DDL in
:mod:`storage.sqlite`; keep them in sync when the schema changes.
"""

DATABASE_GUIDE = """\
DATABASE (SQLite)
All run records live in the SQLite file `.stigmergy/stigmergy.db`, relative to
the workspace root (the `DB_PATH` setting overrides it). Read it with
`run_query(db_path=".stigmergy/stigmergy.db", sql="SELECT ...")`; the tool opens
the file read-only, so only SELECT statements run.

Every record is keyed by `run_id` plus `attempt`. Attempts are numbered from 1;
a run can have several attempts, and the latest is `MAX(attempt)` for that
`run_id`. Timestamps are UTC ISO-8601 strings. Columns ending in `_json` hold
JSON text.

TABLES
- `runs` — one row per run: `run_id` (PK), `goal`, `status`
  ('running'|'completed'|'failed'), `reason`, `created_at`, `updated_at`,
  `finished_at`.
- `attempts` — one row per attempt: `run_id`, `attempt` (PK with run_id),
  `status` ('running'|'planned'|'built'|'build_failed'|'executed'|'passed'|
  'rejected'|'failed'), `reason`, `started_at`, `finished_at`.
- `plans` — `plan_id` (PK), `run_id`, `attempt` (unique), `description`,
  `sequence_json` (ordered task ids), `created_at`.
- `tasks` — `task_id` (PK), `plan_id` (FK), `task_key`, `position`,
  `description`, `relevant_files_json`, `tools_json`, `status`
  ('done'|'incomplete'|'failed', NULL before judging).
- `graph_sources` — `run_id`, `attempt` (PK), `source` (Python graph source),
  `sha256`, `updated_at`.
- `check_results` — `check_id` (PK), `run_id`, `attempt`, `seq`, `rung`,
  `ok` (0/1), `payload_json`, `created_at`.
- `graph_manifests` — `manifest_id` (PK), `run_id`, `attempt` (unique),
  `manifest_json`, `manifest_sha256`, `created_at`.
- `build_failures` — `failure_id` (PK), `run_id`, `attempt` (unique), `reason`,
  `failure_json`, `created_at`.
- `run_reports` — `report_id` (PK), `run_id`, `attempt` (unique), `outcome`,
  `summary`, `report_json`, `created_at`.
- `verdicts` — `verdict_id` (PK), `run_id`, `attempt` (unique), `passed`
  (0/1), `summary`, `verdict_json`, `created_at`.
- `artifacts` — `artifact_id` (PK), `run_id`, `attempt`, `name`, `kind`,
  `media_type`, `content` (BLOB), `sha256`, `size_bytes`, `created_at`;
  unique on `(run_id, attempt, name)`. Text artifacts are UTF-8, so read them
  with `CAST(content AS TEXT)`. Canonical `name` values are `plan.json`,
  `graph.py`, `checks.json`, `manifest.json`, `build_failure.json`,
  `report.json`, `verdict.json`; arbitrary artifacts use their bare file name.

EXAMPLES
  SELECT run_id, status, goal, created_at FROM runs ORDER BY created_at DESC LIMIT 10;
  SELECT name, size_bytes, CAST(content AS TEXT) FROM artifacts
   WHERE run_id = '<run_id>' AND attempt = 1 AND name = 'report.json';
"""
