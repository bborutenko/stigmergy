# FeatureBench adapter

An isolated adapter that runs **one real FeatureBench task** through Stigmergy's stdio
MCP server and grades the resulting patch with FeatureBench's own `fb eval`.

The adapter lives under `benchmarks/featurebench/` (outside `src/`) so Stigmergy itself
has no dependency on FeatureBench, the dataset, or the Docker SDK. Stigmergy is launched
as an ordinary MCP server pointed at a task workspace and told to run the task's
`problem_statement`; it never knows it is being benchmarked.

## Files

| File | Runs under | Purpose |
| --- | --- | --- |
| `run_task.py` | FeatureBench's Python 3.12 tool venv | Task loading, container setup/isolation, invoking Stigmergy, patch extraction, `fb eval`, `diagnostics.json`. |
| `stigmergy_mcp_invoke.py` | Repo Python 3.14 venv | Launches `src/main.py` over stdio MCP, calls `run(goal=...)`, writes MCP artifacts. |
| `tasks.smoke.txt` | — | One CPU-only lite task for a smoke run. |
| `runs/` | — | Output directory (gitignored; no run outputs are committed). |

## Prerequisites

- **Docker.** Works with a Colima Unix socket. The adapter uses `docker.from_env()`,
  which follows the current Docker context.
- **FeatureBench** installed in its own Python 3.12 uv tool venv:

  ```bash
  uv tool install --python 3.12 featurebench
  ```

  This provides `~/.local/bin/fb` and the interpreter
  `~/.local/share/uv/tools/featurebench/bin/python`. For the eval step, `fb` must be on
  `PATH` (or beside the interpreter that runs `run_task.py`).
- **The Stigmergy repo venv** on Python 3.14, synced with `uv sync --extra providers`.
- **Dataset** `LiberCoders/FeatureBench` at revision `v1.1` available to `datasets`
  (cached locally after first load).
- **Model credentials** for the host MCP server: set in the repository-root `.env` or in
  the environment (the invoke script inherits host env for the MCP child process).
- **Task images**: FeatureBench images are large; see [Disk and practical notes](#disk-and-practical-notes).

### Two-interpreter design

The dataset, FeatureBench package and Docker SDK are installed in the FeatureBench tool
venv, while Stigmergy runs under the repo's Python 3.14 venv. `run_task.py` therefore
spawns `stigmergy_mcp_invoke.py` via:

```bash
uv run --project <repo> --no-sync python benchmarks/featurebench/stigmergy_mcp_invoke.py ...
```

(`run_task.py` falls back to `<repo>/.venv/bin/python` if `uv` is not on `PATH`.)

## Pipeline (`run_task.py`)

1. **Load task row** from `LiberCoders/FeatureBench`, split given by `--split`, revision
   `v1.1`, by `instance_id`. The level is derived from the `.lv1` / `.lv2` suffix.
2. **Check GPU requirement** (`need_gpu=true`): GPU tasks are refused by default and
   allowed only when `--allow-gpu` is passed (requires a working NVIDIA Container Toolkit).
3. **Check the task image** locally; pull only with `--allow-pull`.
4. **Prepare run directories** (`workspace/`, `artifacts/`, `eval/`). The run directory
   must not exist non-empty.
5. **Write `problem_statement.txt`** — the only task content exposed to Stigmergy.
6. **Create the container** with a unique name `stigmergy-fb-<12 hex>`, labels
   `stigmergy.benchmark=featurebench` and `stigmergy.instance_id=<id>`, and a read-write
   bind mount `workspace/ → <docker-workdir>` (default `/testbed`).
7. **Initialize the FeatureBench runtime** with
   `RuntimeHandler.initialize_runtime(container, instance, white_box=False)`. The log is
   written to `artifacts/runtime_init.log`.
8. **Post-init sanity checks** (fail closed): `/root/my_repo` and `/tmp/mask.patch` are
   gone; for `lv1` tasks, none of the FAIL_TO_PASS test files remain in the workspace;
   `workspace/.git` exists; the workspace contains at least one file.
9. **Disconnect the container from all Docker networks** and verify none remain
   attached. Skipped only with `--keep-network` (debug).
10. **Invoke Stigmergy** via `stigmergy_mcp_invoke.py` with the problem statement as the
    goal. `patch`, `test_patch`, `FAIL_TO_PASS` and `PASS_TO_PASS` stay in the adapter
    process and are never passed to the server. The invoke script sets `WORKSPACE_ROOT`,
    `DB_PATH`, `STIGMERGY_EXEC_BACKEND=docker`, `STIGMERGY_DOCKER_CONTAINER`,
    `STIGMERGY_DOCKER_WORKDIR` and `STIGMERGY_DOCKER_TIMEOUT_S` on the MCP child.
11. **Move `.stigmergy` state** from the workspace to `artifacts/stigmergy-state/` and
    delete it from the workspace, so logs cannot enter the patch.
12. **Extract the patch** with `handler.complete_runtime(container, instance)` and write
    `artifacts/patch.diff`.
13. **Verify the patch** does not contain `.stigmergy`; if it does, the run fails and
    no prediction is written.
14. **Write `predictions.jsonl`** (`eval/predictions.jsonl`) with `instance_id`,
    `model_patch`, `model_name_or_path`, `n_attempt: 1`, `success`.
15. **Remove the container** (always) and the workspace directory (unless
    `--keep-workspace`).
16. **Run `fb eval`** (unless `--skip-eval`), parse the report, and copy the per-instance
    `report.json` and `test_output.txt` into `<run-dir>/reflection/`.
17. **Write `artifacts/diagnostics.json`** and print a one-line summary (including
    `reflection: <dir>` when reflection files were copied).

## Output layout

```
<run-dir>/                          # default: benchmarks/featurebench/runs/<task-id>
├── workspace/                      # removed after the run unless --keep-workspace
├── artifacts/
│   ├── problem_statement.txt
│   ├── runtime_init.log
│   ├── runtime_complete.log
│   ├── agent.log                   # stdout/stderr of stigmergy_mcp_invoke.py
│   ├── mcp_server.stderr.log       # MCP server stderr
│   ├── mcp_result.json             # ok / is_error / error / result / duration_s
│   ├── mcp_tool_raw.json           # raw MCP content + structuredContent
│   ├── stigmergy.db                # Stigmergy SQLite store for the run
│   ├── stigmergy-state/            # copied <workspace>/.stigmergy (if present)
│   ├── patch.diff                  # extracted patch
│   └── diagnostics.json            # full run diagnostics
├── eval/
│   ├── predictions.jsonl
│   ├── eval.log                    # fb eval stdout/stderr
│   └── ...                         # fb eval outputs (eval_outputs/<id>/attempt-1/report.json)
└── reflection/                     # written after eval when a report.json is found
    ├── report.json                 # copy of the per-instance eval report
    └── test_output.txt             # copy of pytest output (if present)
```

`diagnostics.json` records: `instance_id`, `split`, `image_name`, `container_name`,
`workdir`, `model_name`, `run_dir`, `keep_network`, `keep_workspace`, `skip_eval`,
`timestamps` (`started_at`, `finished_at`), `durations_s` (`total`, `invoke`, `eval`),
`image_source` (`local` / `pulled`), `stigmergy_state_copied`, `stigmergy_invoke`
(`exit_code`, `timed_out`, `duration_s`), `mcp_result` (summary of `mcp_result.json`),
`plan` (summarized), `patch` (`path`, `bytes`, `is_none`, `has_stigmergy_state`),
`predictions` (`path`, `success`), `eval` (whether eval ran, `report_path`,
`test_output_path` — the fb eval `test_output.txt` if present, `resolved`, `pass_rate`,
F2P/P2P counts, `failing_tests` with `FAIL_TO_PASS` / `PASS_TO_PASS` lists of failing
test names from `report.json`, `patch_successfully_applied`, `patch_exists`, `error`),
`reflection` (`dir`, `report_path`, `test_output_path`; `null` until eval produces a
report), `workspace_removed`, `success`, `adapter_error`.

## CLI flags

`run_task.py` (via `--help`):

| Flag | Default | Meaning |
| --- | --- | --- |
| `--split` | *(required)* | FeatureBench dataset split (e.g. `lite`). |
| `--task-id` | *(required)* | FeatureBench `instance_id`. |
| `--run-dir` | `benchmarks/featurebench/runs/<task-id>` | Run output directory. Must be new or empty. |
| `--docker-workdir` | `/testbed` | Container working directory bind-mounted to the workspace. |
| `--docker-timeout-s` | `120` | Per-shell-command timeout inside the container. |
| `--overall-timeout-s` | `3600` | Overall Stigmergy invocation timeout. |
| `--model-name` | `stigmergy-deepseek-v4.1-flash` | `model_name_or_path` recorded in `predictions.jsonl`. |
| `--keep-network` | off | Debug only: do not disconnect the container from networks after init. |
| `--allow-gpu` | off | Allow tasks with `need_gpu=true` (requires NVIDIA Container Toolkit). |
| `--allow-pull` | off | Pull the task image if it is not present locally. |
| `--skip-eval` | off | Skip `fb eval` after patch extraction. |
| `--keep-workspace` | off | Keep `<run-dir>/workspace` after patch extraction. |

Exit codes: `0` success, `1` adapter/pipeline error (recorded in `adapter_error`), `2`
invalid arguments or run directory.

## Smoke task

`tasks.smoke.txt` lists one CPU-only lite task:

```
Netflix__metaflow.b390a8d4.test_stub_generator.7bf08c98.lv1
```

Its image is `libercoders/featurebench-specs_metaflow-instance_87a4ffa7`.

Run it with the FeatureBench tool interpreter:

```bash
~/.local/share/uv/tools/featurebench/bin/python benchmarks/featurebench/run_task.py \
  --split lite \
  --task-id Netflix__metaflow.b390a8d4.test_stub_generator.7bf08c98.lv1 \
  --run-dir benchmarks/featurebench/runs/metaflow-smoke
```

The command runs the full pipeline (including `fb eval` unless `--skip-eval` is given).
Progress and the final summary are printed; full details land in
`<run-dir>/artifacts/diagnostics.json`. To see what happened in the benchmark:

- `success` and `adapter_error` — whether the adapter pipeline completed;
- `stigmergy_invoke` / `mcp_result` — exit code and Stigmergy's own result;
- `patch` — path, size, whether extraction returned `None`;
- `eval` — `resolved`, `pass_rate`, F2P/P2P pass/fail counts, and `failing_tests` (the
  names of failing FAIL_TO_PASS and PASS_TO_PASS tests);
- `reflection` — the stable copy of the eval report and pytest output under
  `<run-dir>/reflection/`.

This document does not claim the smoke run passes.

To grade a saved run separately (for example after `--skip-eval`):

```bash
fb eval -p benchmarks/featurebench/runs/metaflow-smoke/eval/predictions.jsonl \
  --split lite \
  --task-id Netflix__metaflow.b390a8d4.test_stub_generator.7bf08c98.lv1 \
  --n-concurrent 1
```

`resolved` is true only when the extracted patch passes the task's FAIL_TO_PASS and
PASS_TO_PASS tests in the FeatureBench evaluation environment; `pass_rate` is the
fraction of tests passed. **Stigmergy's own Judger verdict (`status`, `passed` in
`mcp_result`) is not the benchmark score** — only `fb eval`'s report is.

## Failure modes

| Condition | Behaviour |
| --- | --- |
| Image missing locally, `--allow-pull` not set | Stops before creating a container; prints the `docker pull` command. |
| Run directory exists and is non-empty | Stops before doing anything (`choose a new --run-dir`). |
| `need_gpu=true` task without `--allow-gpu` | Refused; passing `--allow-gpu` requires a GPU-enabled Docker host. |
| `initialize_runtime` returns false | Stops; stderr carries the log tail; see `runtime_init.log`. |
| Post-init sanity check fails | Stops with the specific check in `adapter_error`. |
| Network still attached after disconnect | Stops; `--keep-network` skips disconnection entirely. |
| Stigmergy invoke times out or exits non-zero | Patch is still extracted, prediction written with `success=false`, then reported as an error. |
| `complete_runtime` returns `None` | Reported as patch extraction failure. |
| Patch contains `.stigmergy` | Refused; no prediction is written. |
| `fb` not on `PATH` beside the interpreter | Eval step fails with a message naming `fb`. |
| `fb eval` exits non-zero or produces no `report.json` | Reported with the path to `eval/eval.log`; no `reflection/` bundle is written. |

## Disk and practical notes

- FeatureBench images are large: roughly 10–19 GB compressed, and about 28 GB on disk for
  the metaflow smoke image. Pull one image at a time.
- `lite` has 30 tasks: 11 CPU-only (mlflow ×7, metaflow ×1, astropy ×2, pydantic ×1)
  and 19 with `need_gpu=true`; `fast` has 100 tasks.
- GPU tasks require an NVIDIA GPU, Docker with `nvidia-container-runtime`, and
  `nvidia-container-toolkit`; pass `--allow-gpu` to opt in.
- The adapter never pulls an image unless `--allow-pull` is passed.
- `runs/` is gitignored.

## Isolation and leakage rules

- White-box mode is disabled (`white_box=False`).
- FAIL_TO_PASS test files are removed by runtime initialization and verified absent for
  `lv1` tasks before the agent runs.
- The container is disconnected from all Docker networks and verified isolated before
  Stigmergy is invoked (unless `--keep-network`).
- Only `problem_statement` is exposed; `patch`, `test_patch`, `FAIL_TO_PASS` and
  `PASS_TO_PASS` stay in the adapter process.
- Host credentials stay on the host: `stigmergy_mcp_invoke.py` passes host env to the
  MCP server child, while `DockerExecBackend` gives the Docker CLI only its whitelist of
  Docker-related variables and never copies host env into the container.
- `.stigmergy` state is moved out of the workspace before patch extraction and the
  extracted patch is rejected if it mentions `.stigmergy`.
- The container is removed in a `finally` block even when the pipeline fails.
