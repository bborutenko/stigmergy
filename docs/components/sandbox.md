# Sandbox

> Path: **`src/sandbox/`** · isolates the Builder's authoring step

**Status:** **implemented** for authoring (`run_authoring`). It does **not** run
dynamic-graph nodes; node execution inside a sandbox is **(planned)**.

---

## What it is

The sandbox runs one authoring attempt: it takes the generated `graph.py` and the `Plan`,
executes the file in a child interpreter, and returns either a `GraphManifest` or
diagnostics. It never imports the generated code into the parent process.

The generated file is untrusted model output, but this sandbox is **hygiene, not a
security boundary**. It removes the obvious ways generated code can reach the host or the
network; it does not contain a determined attacker.

---

## What one attempt does

`run_authoring(*, source, plan, workspace, timeout_s) -> AuthoringResult`:

1. creates `workspace/` and `workspace/tmp/`;
2. writes `graph.py`, `plan.json` and clears any stale `result.json`;
3. starts a child:

   ```text
   python -I launcher.py graph.py plan.json result.json
   ```

   wrapped as `sandbox-exec -f deny_network.sb ...` when `sandbox-exec` is on `PATH`;
4. scrubs the environment and caps resources (below);
5. reads `result.json`, which always says `{"ok": true, "manifest": ...}` or
   `{"ok": false, "diagnostics": [...]}`.

`AuthoringResult` carries `ok`, `manifest`, `diagnostics`, `exit_code`, `timed_out`,
`duration_ms` and `stderr_tail`. An authoring failure never raises; it is returned.

The child runs `src/workflow/launcher.py`, which loads the generated file with
`importlib.util.spec_from_file_location`. The file's directory is never put on
`sys.path`, so a sibling `workflow.py` or `contracts.py` in the workspace cannot shadow
the real packages.

---

## Isolation actually applied

| Dimension | What the code does |
|---|---|
| **Interpreter** | `python -I`: no user site-packages, no `PYTHONPATH`. |
| **Environment** | Only `PATH=/usr/bin:/bin`, `HOME=<workspace>`, `TMPDIR=<workspace>/tmp`, `LANG`. No API key, no inherited variables. |
| **Working directory** | The attempt's `workspace/`. |
| **Network** | `sandbox-exec` with `(deny network*)` on macOS. Absent on other platforms: the command still runs, but network isolation is **not** enforced. |
| **CPU** | `RLIMIT_CPU` set to `max(1, int(timeout_s))` seconds, as a backstop. |
| **Wall clock** | `subprocess.communicate(timeout=timeout_s)`; on expiry the whole process group is killed with `SIGKILL`. |
| **Stdin/stdout** | `/dev/null`; stderr is captured and its last 2,000 characters kept. |
| **Memory** | **No limit.** `RLIMIT_AS` cannot be lowered on macOS, so none is set. |

Callers that need the network guarantee must check `sandbox-exec` themselves;
`run_authoring` does not fail when it is missing.

---

## Honest limits

- **Not a security boundary.** It assumes the generated code is a fallible model's
  output, not an adversary with knowledge of the host. There is no seccomp, no user
  namespace, no filesystem confinement beyond the working directory and no memory cap.
- **Authoring only.** Nothing here protects General agents during a dynamic-graph run,
  nor the Planner's `execute` tool. A General instance's `execute` and the Planner's
  read-only `execute` run on the host via `LocalShellBackend` by default (working
  directory at the workspace root, `inherit_env=False` scrubs the environment) and are
  **not sandboxed**; this is a temporary deviation, and node isolation is planned. With
  `STIGMERGY_EXEC_BACKEND=docker`, `execute` instead runs via `docker exec` in an
  already-running container bind-mounted from the workspace root, while file tools stay
  on the host; startup checks fail closed. See the README section "Shell execution
  backends" and `benchmarks/featurebench/README.md`.
- **Filesystem writes are not confined.** The child's working directory is the workspace,
  but the profile allows the default filesystem policy; code that writes an absolute path
  elsewhere is not stopped by this layer.
- **Platform-specific.** The network deny profile is macOS `sandbox-exec`. On Linux the
  child runs without network isolation.

A container is the documented next step, and is required before shell execution,
package installation or multi-user access can be safely granted. Shell execution is
already granted today — the General agent's `execute` and the Planner's read-only
`execute` — and runs on the host by default (or in a configured Docker container when
`STIGMERGY_EXEC_BACKEND=docker` is set); this is a temporary deviation, and a
container-grade sandbox for node execution is planned.

---

## Planned

- Extending the isolation to dynamic-graph node execution, including the General
  agent's `execute` and `delete` tools, and the Planner's `execute`.
- A container-based runner (the boundary the design actually needs before `execute` is
  ever granted).

---

## Cross-references

- Who launches it: [`builder.md`](./builder.md).
- What the child runs: [`builder.md`](./builder.md) §"The verification ladder".
- Isolation decision: [`contracts/decisions.md`](../contracts/decisions.md) `ADR-10`
  (supersedes ADR-7 for the implemented boundary).
