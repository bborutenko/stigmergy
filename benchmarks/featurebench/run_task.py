"""Isolated FeatureBench adapter for one Stigmergy task.

Runs under FeatureBench's own Python 3.12 virtualenv (the environment that has
``featurebench``, ``datasets`` and the Docker SDK installed). It prepares a
FeatureBench task container, invokes Stigmergy through
``stigmergy_mcp_invoke.py`` (which runs under the repository's Python 3.14
virtualenv), extracts the resulting git patch, and optionally evaluates it with
``fb eval``.

Only the task's ``problem_statement`` is exposed to Stigmergy. The patch,
test_patch, FAIL_TO_PASS and PASS_TO_PASS fields never leave this process.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATASET = "LiberCoders/FeatureBench"
DEFAULT_REVISION = "v1.1"
DEFAULT_MODEL_NAME = "stigmergy-deepseek-v4.1-flash"
DEFAULT_DOCKER_WORKDIR = "/testbed"
DEFAULT_DOCKER_TIMEOUT_S = 120
DEFAULT_OVERALL_TIMEOUT_S = 3600
INVOKE_GRACE_S = 120
INVOKE_SCRIPT = Path("benchmarks") / "featurebench" / "stigmergy_mcp_invoke.py"

logger = logging.getLogger("stigmergy.featurebench.adapter")


class BenchmarkError(Exception):
    """An adapter, setup, or invocation failure with a user-facing message."""


# --------------------------------------------------------------------------- args


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {value!r}") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {value!r}")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run one FeatureBench task through Stigmergy in an isolated Docker "
            "container and extract its patch."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--split", required=True, help="FeatureBench dataset split (e.g. lite)")
    parser.add_argument("--task-id", required=True, help="FeatureBench instance_id")
    parser.add_argument(
        "--run-dir",
        default=None,
        help=(
            "Directory for this run's workspace/artifacts/eval outputs. "
            "Defaults to benchmarks/featurebench/runs/<task-id>."
        ),
    )
    parser.add_argument(
        "--docker-workdir",
        default=DEFAULT_DOCKER_WORKDIR,
        help="Container working directory bind-mounted to the workspace.",
    )
    parser.add_argument(
        "--docker-timeout-s",
        type=_positive_int,
        default=DEFAULT_DOCKER_TIMEOUT_S,
        help="Per-shell-command timeout inside the container, in seconds.",
    )
    parser.add_argument(
        "--overall-timeout-s",
        type=_positive_int,
        default=DEFAULT_OVERALL_TIMEOUT_S,
        help="Overall Stigmergy invocation timeout, in seconds.",
    )
    parser.add_argument(
        "--model-name",
        default=DEFAULT_MODEL_NAME,
        help="model_name_or_path recorded in predictions.jsonl.",
    )
    parser.add_argument(
        "--keep-network",
        action="store_true",
        help="Debug only: do not disconnect the container from Docker networks after init.",
    )
    parser.add_argument(
        "--allow-gpu",
        action="store_true",
        help=(
            "Allow tasks whose FeatureBench runtime config has need_gpu=true. "
            "Requires a working NVIDIA Container Toolkit setup; without this flag "
            "GPU tasks are refused."
        ),
    )
    parser.add_argument(
        "--allow-pull",
        action="store_true",
        help="Pull the task image if it is not already present locally.",
    )
    parser.add_argument(
        "--skip-eval",
        action="store_true",
        help="Skip the 'fb eval' step after patch extraction.",
    )
    parser.add_argument(
        "--keep-workspace",
        action="store_true",
        help="Do not delete the run's workspace directory after patch extraction.",
    )
    return parser


def normalize_workdir(workdir: str) -> str:
    """Validate a container working directory (absolute POSIX path, not root)."""
    if not isinstance(workdir, str) or not workdir.strip():
        raise BenchmarkError("--docker-workdir must be a non-empty absolute POSIX path")
    if "\\" in workdir:
        raise BenchmarkError(f"--docker-workdir must be a POSIX path, got {workdir!r}")
    if not workdir.startswith("/"):
        raise BenchmarkError(f"--docker-workdir must be absolute, got {workdir!r}")
    parts = [part for part in workdir.split("/") if part]
    if ".." in parts:
        raise BenchmarkError(f"--docker-workdir must not contain '..', got {workdir!r}")
    if not parts:
        raise BenchmarkError("--docker-workdir must not be the filesystem root '/'")
    return "/" + "/".join(parts)


# --------------------------------------------------------------------- run dirs


@dataclass(frozen=True)
class RunPaths:
    run_dir: Path
    workspace: Path
    artifacts: Path
    eval_dir: Path


def prepare_run_directories(run_dir: Path, repo_root: Path) -> RunPaths:
    """Create and validate the run directory layout."""
    run_dir = Path(run_dir).expanduser().resolve()
    repo_root = Path(repo_root).expanduser().resolve()
    if run_dir.exists():
        if not run_dir.is_dir():
            raise BenchmarkError(f"run directory exists and is not a directory: {run_dir}")
        if any(run_dir.iterdir()):
            raise BenchmarkError(
                f"run directory already exists and is non-empty: {run_dir}; "
                "choose a new --run-dir"
            )
    run_dir.mkdir(parents=True, exist_ok=True)

    workspace = (run_dir / "workspace").resolve()
    if not workspace.is_relative_to(run_dir):
        raise BenchmarkError(f"workspace {workspace} is not inside run directory {run_dir}")
    if workspace == repo_root:
        raise BenchmarkError("workspace must not be the repository root")
    if workspace.exists() and any(workspace.iterdir()):
        raise BenchmarkError(f"workspace directory is non-empty: {workspace}")
    workspace.mkdir(parents=True, exist_ok=True)

    artifacts = (run_dir / "artifacts").resolve()
    eval_dir = (run_dir / "eval").resolve()
    artifacts.mkdir(parents=True, exist_ok=True)
    eval_dir.mkdir(parents=True, exist_ok=True)

    # Re-check after creation: the workspace must remain strictly inside run_dir
    # and never alias the repository root.
    if not workspace.is_relative_to(run_dir) or workspace == repo_root:
        raise BenchmarkError(f"refusing unsafe workspace path: {workspace}")

    return RunPaths(run_dir=run_dir, workspace=workspace, artifacts=artifacts, eval_dir=eval_dir)


# -------------------------------------------------------------------- task data


def parse_level_from_instance_id(instance_id: str) -> int:
    """Return 1 for a '.lv1' instance_id and 2 for '.lv2'; reject anything else."""
    last = instance_id.rsplit(".", 1)[-1] if instance_id else ""
    if last == "lv1":
        return 1
    if last == "lv2":
        return 2
    raise BenchmarkError(f"cannot determine FeatureBench level from instance_id {instance_id!r}")


def load_task_row(split: str, instance_id: str) -> dict[str, Any]:
    """Load one dataset row by instance_id from the cached FeatureBench dataset."""
    from datasets import load_dataset  # type: ignore[import-not-found]

    try:
        dataset = load_dataset(DEFAULT_DATASET, split=split, revision=DEFAULT_REVISION)
    except Exception as exc:  # noqa: BLE001 - surfaced with context below
        raise BenchmarkError(
            f"could not load dataset {DEFAULT_DATASET!r} split {split!r} "
            f"revision {DEFAULT_REVISION!r}: {exc}"
        ) from exc

    for row in dataset:
        if row.get("instance_id") == instance_id:
            return dict(row)
    raise BenchmarkError(
        f"instance_id {instance_id!r} not found in {DEFAULT_DATASET} split {split!r} "
        f"revision {DEFAULT_REVISION!r}"
    )


def build_task_instance(
    row: dict[str, Any], *, allow_gpu: bool = False
) -> tuple[Any, dict[str, Any]]:
    """Build a FeatureBench TaskInstance and its Docker runtime config.

    GPU tasks are refused unless ``allow_gpu`` is set: the default pipeline is
    CPU-only, while a host with NVIDIA Container Toolkit can opt in.
    """
    from featurebench.infer.models import TaskInstance  # type: ignore[import-not-found]

    row_dict = dict(row)
    instance_id = str(row_dict.get("instance_id") or "")
    level = parse_level_from_instance_id(instance_id)
    data = {**row_dict, "level": level}
    try:
        instance = TaskInstance.from_dict(data)
    except Exception as exc:  # noqa: BLE001
        raise BenchmarkError(f"invalid FeatureBench task row for {instance_id!r}: {exc}") from exc

    config = instance.get_docker_runtime_config()
    if config.get("need_gpu") and not allow_gpu:
        raise BenchmarkError(
            f"task {instance_id!r} requires a GPU (need_gpu=true); "
            "pass --allow-gpu to run GPU tasks"
        )
    return instance, dict(config)


def write_problem_statement(artifacts: Path, instance: Any) -> Path:
    """Persist only the task's problem statement for Stigmergy."""
    path = artifacts / "problem_statement.txt"
    path.write_text(str(instance.problem_statement), encoding="utf-8")
    return path


# ----------------------------------------------------------------------- docker


def check_or_pull_image(
    client: Any, image_name: str, *, allow_pull: bool
) -> str:
    """Verify the image is present locally; optionally pull it. Returns mode."""
    import docker  # type: ignore[import-not-found]

    try:
        client.images.get(image_name)
        return "local"
    except docker.errors.ImageNotFound:
        if not allow_pull:
            raise BenchmarkError(
                f"Docker image {image_name!r} is not present locally; "
                f"pull it first with: docker pull {image_name}"
            ) from None
        logger.info("Pulling missing image %s", image_name)
        try:
            client.images.pull(image_name)
        except docker.errors.DockerException as exc:
            raise BenchmarkError(f"failed to pull image {image_name!r}: {exc}") from exc
        return "pulled"
    except docker.errors.DockerException as exc:
        raise BenchmarkError(f"failed to inspect local image {image_name!r}: {exc}") from exc


def _container_path_exists(container: Any, path: str) -> bool:
    result = container.exec_run(["test", "-e", path])
    return result.exit_code == 0


def _exec_output_text(result: Any) -> str:
    output = getattr(result, "output", b"")
    if isinstance(output, bytes):
        return output.decode("utf-8", errors="replace")
    return str(output or "")


def configure_git_safe_directory(container: Any, workdir: str) -> None:
    """Allow root inside the container to operate on a host-owned bind mount.

    On Linux the workspace directory is owned by the host user while FeatureBench
    runs container commands as root. Git then rejects the bind-mounted repository
    with "detected dubious ownership", which breaks FeatureBench runtime init.
    Marking the workdir as a safe directory for the container root avoids that.
    """
    result = container.exec_run(
        ["git", "config", "--global", "--add", "safe.directory", workdir]
    )
    if getattr(result, "exit_code", 1) != 0:
        raise BenchmarkError(
            f"failed to configure git safe.directory for {workdir}: "
            f"{_exec_output_text(result).strip()}"
        )


def configure_apt_mirror(container: Any, mirror: str) -> None:
    """Point the container's Ubuntu apt sources at ``mirror`` before init.

    FeatureBench's runtime init runs ``apt-get update``; images built with a
    distant default mirror can make that step take tens of minutes. Opt in with
    STIGMERGY_FB_APT_MIRROR, e.g. http://archive.ubuntu.com/ubuntu.
    """
    normalized = mirror.rstrip("/")
    if not normalized.startswith(("http://", "https://")):
        raise BenchmarkError(
            f"STIGMERGY_FB_APT_MIRROR must be an http(s) URL, got {mirror!r}"
        )
    if any(ch in normalized for ch in ("|", " ", "\t", "\n")):
        raise BenchmarkError(
            f"STIGMERGY_FB_APT_MIRROR contains unsupported characters: {mirror!r}"
        )
    result = container.exec_run(
        [
            "sed",
            "-i",
            f"s|http://mirrors.aliyun.com/ubuntu|{normalized}|g",
            "/etc/apt/sources.list",
        ]
    )
    if getattr(result, "exit_code", 1) != 0:
        raise BenchmarkError(
            f"failed to configure apt mirror {normalized!r}: "
            f"{_exec_output_text(result).strip()}"
        )


def restore_workspace_ownership(container: Any, workdir: str) -> bool:
    """Chown the workspace back to the host user before host-side cleanup.

    Container commands run as root and create root-owned files in the bind
    mount. On Linux the host user cannot copy or delete those files until their
    ownership is restored.
    """
    if not hasattr(os, "getuid") or not hasattr(os, "getgid"):
        return False
    uid = os.getuid()
    gid = os.getgid()
    ownership = f"{uid}:{gid}"
    try:
        result = container.exec_run(["chown", "-R", ownership, workdir])
    except Exception as exc:  # noqa: BLE001 - cleanup must not mask the run outcome
        logger.warning("failed to restore workspace ownership to %s: %s", ownership, exc)
        return False
    if getattr(result, "exit_code", 1) != 0:
        logger.warning(
            "failed to restore workspace ownership to %s: %s",
            ownership,
            _exec_output_text(result).strip(),
        )
        return False
    return True


def check_post_init_sanity(
    container: Any,
    instance: Any,
    workspace: Path,
) -> None:
    """Fail closed if the initialized task container is not in expected shape."""
    from featurebench.utils.identifiers import testbed_test_file  # type: ignore[import-not-found]

    for forbidden in ("/root/my_repo", "/tmp/mask.patch"):
        if _container_path_exists(container, forbidden):
            raise BenchmarkError(
                f"post-init sanity check failed: {forbidden} still exists in container"
            )

    if int(instance.level) == 1:
        for test_id in instance.fail_to_pass or []:
            container_path = testbed_test_file(test_id)
            relative = container_path.removeprefix("/testbed/")
            candidate = workspace / relative
            if candidate.exists():
                raise BenchmarkError(
                    "post-init sanity check failed: FAIL_TO_PASS test file still "
                    f"present in workspace: {relative}"
                )

    git_dir = workspace / ".git"
    if not git_dir.is_dir():
        raise BenchmarkError(f"post-init sanity check failed: workspace has no .git at {git_dir}")

    file_count = sum(
        1
        for path in workspace.rglob("*")
        if path.is_file() and ".git" not in path.relative_to(workspace).parts
    )
    if file_count <= 0:
        raise BenchmarkError("post-init sanity check failed: workspace contains no files")


def isolate_container_network(client: Any, container: Any) -> None:
    """Disconnect the container from every Docker network and verify it is isolated."""
    import docker  # type: ignore[import-not-found]

    container.reload()
    network_settings = container.attrs.get("NetworkSettings") or {}
    attached = list((network_settings.get("Networks") or {}).keys())

    for network_name in attached:
        try:
            network = client.networks.get(network_name)
            network.disconnect(container, force=True)
        except docker.errors.NotFound:
            # The network may already be gone; try the API by name before failing.
            try:
                client.api.disconnect_container_from_network(
                    container.id, network_name, force=True
                )
            except docker.errors.DockerException as exc:
                raise BenchmarkError(
                    f"failed to disconnect container from network {network_name!r}: {exc}"
                ) from exc
        except docker.errors.DockerException as exc:
            raise BenchmarkError(
                f"failed to disconnect container from network {network_name!r}: {exc}"
            ) from exc

    container.reload()
    remaining = list(
        ((container.attrs.get("NetworkSettings") or {}).get("Networks") or {}).keys()
    )
    if remaining:
        raise BenchmarkError(
            "network isolation failed: container is still attached to "
            f"{', '.join(sorted(remaining))}"
        )


def _read_log_tail(path: Path, max_chars: int = 4000) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return f"(could not read {path})"
    return text[-max_chars:] if len(text) > max_chars else text


# ------------------------------------------------------------- invoke / state


def build_invoke_command(
    *,
    repo_root: Path,
    workspace: Path,
    container_name: str,
    workdir: str,
    docker_timeout_s: int,
    goal_file: Path,
    artifacts_dir: Path,
    overall_timeout_s: int,
) -> list[str]:
    """Assemble the command that runs stigmergy_mcp_invoke.py in the repo venv."""
    script = repo_root / INVOKE_SCRIPT
    if not script.is_file():
        raise BenchmarkError(f"invoke script not found: {script}")

    uv = shutil.which("uv")
    if uv is not None:
        prefix = [
            uv,
            "run",
            "--project",
            str(repo_root),
            "--no-sync",
            "python",
            str(script),
        ]
    else:
        venv_python = repo_root / ".venv" / "bin" / "python"
        if not venv_python.is_file():
            raise BenchmarkError(
                "neither 'uv' on PATH nor .venv/bin/python is available to run "
                "stigmergy_mcp_invoke.py"
            )
        prefix = [str(venv_python), str(script)]

    return [
        *prefix,
        "--workspace",
        str(workspace),
        "--container",
        container_name,
        "--workdir",
        workdir,
        "--docker-timeout-s",
        str(docker_timeout_s),
        "--goal-file",
        str(goal_file),
        "--artifacts-dir",
        str(artifacts_dir),
        "--overall-timeout-s",
        str(overall_timeout_s),
    ]


def _kill_process_group(proc: subprocess.Popen[bytes]) -> None:
    try:
        if hasattr(os, "killpg"):
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        else:  # pragma: no cover - non-POSIX fallback
            proc.kill()
    except (ProcessLookupError, PermissionError):
        try:
            proc.kill()
        except OSError:
            pass


def run_stigmergy_invoke(
    command: list[str],
    *,
    repo_root: Path,
    log_path: Path,
    timeout_s: int,
) -> dict[str, Any]:
    """Run stigmergy_mcp_invoke.py with stdout/stderr captured to log_path."""
    started = time.monotonic()
    timed_out = False
    exit_code: int | None = None

    with log_path.open("wb") as log_handle:
        proc = subprocess.Popen(  # noqa: S603 - fixed argv, inherited host env
            command,
            cwd=str(repo_root),
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            exit_code = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_process_group(proc)
            try:
                exit_code = proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                exit_code = proc.wait()

    return {
        "exit_code": exit_code,
        "timed_out": timed_out,
        "duration_s": round(time.monotonic() - started, 3),
    }


def move_stigmergy_state(workspace: Path, artifacts: Path) -> bool:
    """Copy <workspace>/.stigmergy into artifacts/stigmergy-state, then remove it.

    Returns True when a state directory was found and copied. Removing it before
    patch extraction keeps logs out of the git patch.
    """
    state_dir = workspace / ".stigmergy"
    had_state = state_dir.exists() or state_dir.is_symlink()
    if had_state:
        destination = artifacts / "stigmergy-state"
        if destination.exists():
            if destination.is_dir() and not destination.is_symlink():
                shutil.rmtree(destination)
            else:
                destination.unlink()
        if state_dir.is_dir() and not state_dir.is_symlink():
            shutil.copytree(state_dir, destination, symlinks=True)
        else:
            shutil.copy2(state_dir, destination, follow_symlinks=False)
        if state_dir.is_dir() and not state_dir.is_symlink():
            shutil.rmtree(state_dir)
        else:
            state_dir.unlink()
    return had_state


def patch_contains_stigmergy_state(patch_text: str) -> bool:
    """True when the extracted patch mentions the agent's .stigmergy state dir."""
    return ".stigmergy" in patch_text


# ------------------------------------------------------------------ predictions


def build_prediction_record(
    *,
    instance_id: str,
    patch: str | None,
    model_name: str,
    success: bool,
) -> dict[str, Any]:
    submitted_patch = patch if (success and patch is not None) else ""
    return {
        "instance_id": instance_id,
        "model_patch": submitted_patch,
        "model_name_or_path": model_name,
        "n_attempt": 1,
        "success": bool(success),
    }


def write_predictions(path: Path, record: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False)
    path.write_text(line + "\n", encoding="utf-8")
    return path


# -------------------------------------------------------------------------- eval


def read_mcp_result(artifacts: Path) -> dict[str, Any]:
    path = artifacts / "mcp_result.json"
    if not path.is_file():
        return {"ok": False, "error": f"missing {path.name}", "result": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "error": f"unreadable {path.name}: {exc}", "result": None}
    if not isinstance(data, dict):
        return {"ok": False, "error": f"{path.name} is not a JSON object", "result": None}
    return data


def summarize_plan(plan: Any) -> dict[str, Any] | None:
    if not isinstance(plan, dict):
        return None
    tasks = plan.get("tasks")
    return {
        "description": plan.get("description"),
        "tasks": tasks if isinstance(tasks, list) else [],
        "sequence": plan.get("sequence") if isinstance(plan.get("sequence"), list) else [],
    }


def summarize_mcp_result(data: dict[str, Any]) -> dict[str, Any]:
    result = data.get("result")
    result_dict = result if isinstance(result, dict) else {}
    error_value = data.get("error")
    return {
        "ok": bool(data.get("ok")),
        "is_error": bool(data.get("is_error", False)),
        "error": error_value if isinstance(error_value, str) else ("" if error_value is None else str(error_value)),
        "run_id": result_dict.get("run_id"),
        "attempt": result_dict.get("attempt"),
        "status": result_dict.get("status"),
        "passed": result_dict.get("passed"),
        "summary": result_dict.get("summary"),
        "result_error": result_dict.get("error", ""),
        "result_present": isinstance(result, dict),
    }


def select_eval_report(eval_dir: Path, instance_id: str) -> Path | None:
    """Locate the per-instance eval report, falling back to the newest report.json."""
    if not eval_dir.is_dir():
        return None
    candidates = [path for path in eval_dir.rglob("report.json") if path.is_file()]
    if not candidates:
        return None

    def _is_attempt_report(path: Path) -> bool:
        parts = path.parts
        try:
            idx = parts.index("eval_outputs")
        except ValueError:
            return False
        return (
            len(parts) > idx + 3
            and parts[idx + 1] == instance_id
            and parts[idx + 2] == "attempt-1"
        )

    preferred = [path for path in candidates if _is_attempt_report(path)]
    pool = preferred or candidates
    return max(pool, key=lambda path: path.stat().st_mtime)


def parse_eval_report(report_path: Path, instance_id: str) -> dict[str, Any]:
    """Parse an instance report (or a summary report fallback)."""
    test_output = report_path.with_name("test_output.txt")
    parsed: dict[str, Any] = {
        "report_path": str(report_path),
        "test_output_path": str(test_output) if test_output.is_file() else None,
        "resolved": None,
        "pass_rate": None,
        "f2p_success": None,
        "f2p_failure": None,
        "p2p_success": None,
        "p2p_failure": None,
        "failing_tests": {"FAIL_TO_PASS": [], "PASS_TO_PASS": []},
        "patch_successfully_applied": None,
        "patch_exists": None,
        "error": None,
    }
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        parsed["error"] = f"unreadable eval report: {exc}"
        return parsed

    if not isinstance(data, dict):
        parsed["error"] = "eval report is not a JSON object"
        return parsed

    entry = data.get(instance_id)
    if not isinstance(entry, dict):
        # Summary reports key by attempt_1 and carry aggregate fields only.
        attempt = data.get("attempt_1")
        if isinstance(attempt, dict):
            parsed["resolved"] = bool(attempt.get("resolved_instances"))
            parsed["pass_rate"] = attempt.get("pass_rate")
            parsed["error"] = "summary report did not contain per-instance details"
            return parsed
        parsed["error"] = f"eval report missing entry for {instance_id!r}"
        return parsed

    tests_status = entry.get("tests_status") if isinstance(entry.get("tests_status"), dict) else {}
    f2p = tests_status.get("FAIL_TO_PASS") if isinstance(tests_status.get("FAIL_TO_PASS"), dict) else {}
    p2p = tests_status.get("PASS_TO_PASS") if isinstance(tests_status.get("PASS_TO_PASS"), dict) else {}

    f2p_failing = [str(name) for name in (f2p.get("failure") or [])]
    p2p_failing = [str(name) for name in (p2p.get("failure") or [])]
    parsed.update(
        {
            "resolved": bool(entry.get("resolved")),
            "pass_rate": entry.get("pass_rate"),
            "f2p_success": len(f2p.get("success") or []),
            "f2p_failure": len(f2p_failing),
            "p2p_success": len(p2p.get("success") or []),
            "p2p_failure": len(p2p_failing),
            "failing_tests": {
                "FAIL_TO_PASS": f2p_failing,
                "PASS_TO_PASS": p2p_failing,
            },
            "patch_successfully_applied": entry.get("patch_successfully_applied"),
            "patch_exists": entry.get("patch_exists"),
            "error": entry.get("error"),
        }
    )
    return parsed


def copy_eval_reflection(
    run_dir: Path,
    report_path: Path,
    eval_diag: dict[str, Any],
) -> dict[str, Any]:
    """Copy the eval report and pytest output into ``<run_dir>/reflection``.

    The copies give reflection a stable, small bundle that does not depend on
    ``fb eval``'s timestamped output layout.
    """
    reflection_dir = run_dir / "reflection"
    reflection_dir.mkdir(parents=True, exist_ok=True)

    report_copy = reflection_dir / "report.json"
    shutil.copy2(report_path, report_copy)

    test_output_source = eval_diag.get("test_output_path")
    test_output_copy: Path | None = None
    if isinstance(test_output_source, str) and test_output_source:
        source_path = Path(test_output_source)
        if source_path.is_file():
            test_output_copy = reflection_dir / "test_output.txt"
            shutil.copy2(source_path, test_output_copy)

    return {
        "dir": str(reflection_dir),
        "report_path": str(report_copy),
        "test_output_path": str(test_output_copy) if test_output_copy else None,
    }


def run_eval(
    *,
    split: str,
    instance_id: str,
    predictions_path: Path,
    eval_dir: Path,
    log_path: Path,
) -> dict[str, Any]:
    """Run `fb eval` for one prediction and return execution metadata."""
    fb = shutil.which("fb")
    if fb is None:
        sibling = Path(sys.executable).resolve().parent / "fb"
        if sibling.is_file():
            fb = str(sibling)
    if fb is None:
        raise BenchmarkError(
            "FeatureBench 'fb' CLI not found on PATH or beside the current interpreter"
        )

    command = [
        fb,
        "eval",
        "-p",
        str(predictions_path),
        "--split",
        split,
        "--task-id",
        instance_id,
        "--n-concurrent",
        "1",
    ]
    started = time.monotonic()
    with log_path.open("wb") as log_handle:
        proc = subprocess.run(  # noqa: S603 - fixed argv
            command,
            cwd=str(eval_dir),
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            check=False,
        )
    return {
        "ran": True,
        "skip_reason": None,
        "exit_code": proc.returncode,
        "duration_s": round(time.monotonic() - started, 3),
        "command": command,
    }


# ------------------------------------------------------------------- pipeline


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def _empty_eval_diag(skipped: bool, reason: str | None) -> dict[str, Any]:
    return {
        "ran": False,
        "skipped": skipped,
        "skip_reason": reason,
        "exit_code": None,
        "duration_s": None,
        "report_path": None,
        "test_output_path": None,
        "resolved": None,
        "pass_rate": None,
        "f2p_success": None,
        "f2p_failure": None,
        "p2p_success": None,
        "p2p_failure": None,
        "failing_tests": {"FAIL_TO_PASS": [], "PASS_TO_PASS": []},
        "patch_successfully_applied": None,
        "patch_exists": None,
        "error": None,
    }


def run_pipeline(args: argparse.Namespace) -> int:
    started_wall = _utc_now()
    started = time.monotonic()

    try:
        workdir = normalize_workdir(args.docker_workdir)
        run_dir = (
            Path(args.run_dir).expanduser()
            if args.run_dir
            else REPO_ROOT / "benchmarks" / "featurebench" / "runs" / args.task_id
        )
        paths = prepare_run_directories(run_dir, REPO_ROOT)
    except BenchmarkError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    diagnostics: dict[str, Any] = {
        "instance_id": args.task_id,
        "split": args.split,
        "image_name": None,
        "container_name": None,
        "workdir": workdir,
        "model_name": args.model_name,
        "run_dir": str(paths.run_dir),
        "keep_network": bool(args.keep_network),
        "keep_workspace": bool(args.keep_workspace),
        "skip_eval": bool(args.skip_eval),
        "timestamps": {"started_at": started_wall, "finished_at": None},
        "durations_s": {"total": None, "invoke": None, "eval": None},
        "image_source": None,
        "stigmergy_state_copied": False,
        "stigmergy_invoke": {"exit_code": None, "timed_out": False, "duration_s": None},
        "mcp_result": summarize_mcp_result({}),
        "plan": None,
        "patch": {
            "path": str(paths.artifacts / "patch.diff"),
            "bytes": 0,
            "is_none": True,
            "has_stigmergy_state": False,
        },
        "predictions": {"path": str(paths.eval_dir / "predictions.jsonl"), "success": False},
        "eval": _empty_eval_diag(skipped=False, reason=None),
        "reflection": None,
        "success": False,
        "adapter_error": None,
    }

    client = None
    container = None
    cm = None
    handler = None
    instance = None
    patch_text = ""
    adapter_ok = False

    try:
        row = load_task_row(args.split, args.task_id)
        instance, _runtime_config = build_task_instance(
            row, allow_gpu=bool(args.allow_gpu)
        )
        instance_id = str(instance.instance_id)
        image_name = str(instance.image_name)
        diagnostics["instance_id"] = instance_id
        diagnostics["image_name"] = image_name

        # Only the problem statement is written for Stigmergy.
        write_problem_statement(paths.artifacts, instance)

        import docker  # type: ignore[import-not-found]

        try:
            client = docker.from_env()
        except docker.errors.DockerException as exc:
            raise BenchmarkError(f"could not connect to Docker: {exc}") from exc

        diagnostics["image_source"] = check_or_pull_image(
            client, image_name, allow_pull=bool(args.allow_pull)
        )

        from featurebench.infer.container import ContainerManager  # type: ignore[import-not-found]
        from featurebench.infer.runtime import RuntimeHandler  # type: ignore[import-not-found]

        container_name = f"stigmergy-fb-{uuid.uuid4().hex[:12]}"
        diagnostics["container_name"] = container_name
        labels = {
            "stigmergy.benchmark": "featurebench",
            "stigmergy.instance_id": instance_id,
        }

        cm = ContainerManager(logger=logger, env_vars=None)
        container = cm.create_container(
            image_name,
            container_name=container_name,
            working_dir=workdir,
            volumes={str(paths.workspace): {"bind": workdir, "mode": "rw"}},
            labels=labels,
            docker_runtime_config=instance.get_docker_runtime_config(),
        )

        configure_git_safe_directory(container, workdir)
        apt_mirror = os.environ.get("STIGMERGY_FB_APT_MIRROR", "").strip()
        if apt_mirror:
            configure_apt_mirror(container, apt_mirror)

        handler = RuntimeHandler(cm, logger)
        init_log = paths.artifacts / "runtime_init.log"
        ok = handler.initialize_runtime(
            container, instance, log_file=init_log, white_box=False
        )
        if not ok:
            raise BenchmarkError(
                "FeatureBench runtime initialization failed; log tail:\n"
                + _read_log_tail(init_log)
            )

        check_post_init_sanity(container, instance, paths.workspace)

        if not args.keep_network:
            isolate_container_network(client, container)

        invoke_cmd = build_invoke_command(
            repo_root=REPO_ROOT,
            workspace=paths.workspace,
            container_name=container_name,
            workdir=workdir,
            docker_timeout_s=args.docker_timeout_s,
            goal_file=paths.artifacts / "problem_statement.txt",
            artifacts_dir=paths.artifacts,
            overall_timeout_s=args.overall_timeout_s,
        )
        invoke_result = run_stigmergy_invoke(
            invoke_cmd,
            repo_root=REPO_ROOT,
            log_path=paths.artifacts / "agent.log",
            timeout_s=args.overall_timeout_s + INVOKE_GRACE_S,
        )
        diagnostics["stigmergy_invoke"] = invoke_result
        diagnostics["durations_s"]["invoke"] = invoke_result["duration_s"]

        # Restore host ownership before host-side state copying/removal.
        restore_workspace_ownership(container, workdir)

        # Always move logs out and extract the patch, even if invoke failed.
        diagnostics["stigmergy_state_copied"] = move_stigmergy_state(
            paths.workspace, paths.artifacts
        )

        patch = handler.complete_runtime(
            container, instance, log_file=paths.artifacts / "runtime_complete.log"
        )
        patch_text = patch if isinstance(patch, str) else ""
        patch_diff_path = paths.artifacts / "patch.diff"
        patch_diff_path.write_text(patch_text, encoding="utf-8")
        has_state = patch_contains_stigmergy_state(patch_text)
        diagnostics["patch"] = {
            "path": str(patch_diff_path),
            "bytes": len(patch_text.encode("utf-8")),
            "is_none": patch is None,
            "has_stigmergy_state": has_state,
        }

        mcp_data = read_mcp_result(paths.artifacts)
        diagnostics["mcp_result"] = summarize_mcp_result(mcp_data)
        result_obj = mcp_data.get("result")
        if isinstance(result_obj, dict):
            diagnostics["plan"] = summarize_plan(result_obj.get("plan"))

        if has_state:
            raise BenchmarkError(
                "extracted patch contains .stigmergy state; refusing to leak logs into predictions"
            )

        invoke_ok = (
            invoke_result["exit_code"] == 0
            and not invoke_result["timed_out"]
            and patch is not None
        )
        prediction_path = paths.eval_dir / "predictions.jsonl"
        prediction_record = build_prediction_record(
            instance_id=instance_id,
            patch=patch,
            model_name=args.model_name,
            success=invoke_ok,
        )
        write_predictions(prediction_path, prediction_record)
        diagnostics["predictions"] = {
            "path": str(prediction_path),
            "success": bool(invoke_ok),
        }

        if invoke_result["timed_out"]:
            raise BenchmarkError(
                f"Stigmergy invocation timed out after {invoke_result['duration_s']}s"
            )
        if invoke_result["exit_code"] != 0:
            raise BenchmarkError(
                f"Stigmergy invocation failed with exit code {invoke_result['exit_code']}"
            )
        if patch is None:
            raise BenchmarkError("patch extraction failed (complete_runtime returned None)")

        if args.skip_eval:
            diagnostics["eval"] = _empty_eval_diag(
                skipped=True, reason="--skip-eval was supplied"
            )
            adapter_ok = True
            return 0

        eval_meta = run_eval(
            split=args.split,
            instance_id=instance_id,
            predictions_path=prediction_path,
            eval_dir=paths.eval_dir,
            log_path=paths.eval_dir / "eval.log",
        )
        diagnostics["durations_s"]["eval"] = eval_meta["duration_s"]

        report_path = select_eval_report(paths.eval_dir, instance_id)
        eval_diag = _empty_eval_diag(skipped=False, reason=None)
        eval_diag["ran"] = True
        eval_diag["exit_code"] = eval_meta["exit_code"]
        eval_diag["duration_s"] = eval_meta["duration_s"]
        if report_path is not None:
            eval_diag.update(parse_eval_report(report_path, instance_id))
            diagnostics["reflection"] = copy_eval_reflection(
                paths.run_dir, report_path, eval_diag
            )
        else:
            eval_diag["error"] = "no eval report.json found under eval directory"
        diagnostics["eval"] = eval_diag

        if eval_meta["exit_code"] != 0:
            raise BenchmarkError(
                f"'fb eval' failed with exit code {eval_meta['exit_code']}; "
                f"see {paths.eval_dir / 'eval.log'}"
            )
        if report_path is None:
            raise BenchmarkError(
                "eval completed without producing a report.json; "
                f"see {paths.eval_dir / 'eval.log'}"
            )
        adapter_ok = True
        return 0

    except BenchmarkError as exc:
        diagnostics["adapter_error"] = str(exc)
        return 1
    except Exception as exc:  # noqa: BLE001 - converted to diagnostics + nonzero exit
        diagnostics["adapter_error"] = f"{type(exc).__name__}: {exc}"
        return 1
    finally:
        if container is not None:
            restore_workspace_ownership(container, workdir)
            try:
                container.remove(force=True)
            except Exception as cleanup_exc:  # noqa: BLE001 - cleanup must not mask outcome
                logger.warning("failed to remove container: %s", cleanup_exc)

        if not args.keep_workspace and paths.workspace.exists():
            try:
                shutil.rmtree(paths.workspace)
            except OSError as cleanup_exc:
                logger.warning("failed to remove workspace: %s", cleanup_exc)

        diagnostics["workspace_removed"] = not paths.workspace.exists()
        diagnostics["timestamps"]["finished_at"] = _utc_now()
        diagnostics["durations_s"]["total"] = round(time.monotonic() - started, 3)
        diagnostics["success"] = bool(adapter_ok and diagnostics["adapter_error"] is None)
        try:
            _write_json(paths.artifacts / "diagnostics.json", diagnostics)
        except OSError as write_exc:
            logger.warning("failed to write diagnostics.json: %s", write_exc)

        _print_summary(diagnostics)


def _print_summary(diagnostics: dict[str, Any]) -> None:
    eval_info = diagnostics.get("eval") or {}
    invoke = diagnostics.get("stigmergy_invoke") or {}
    print(
        "task={task} success={success} invoke_exit={invoke_exit} "
        "patch_bytes={patch_bytes} resolved={resolved} pass_rate={pass_rate}".format(
            task=diagnostics.get("instance_id"),
            success=diagnostics.get("success"),
            invoke_exit=invoke.get("exit_code"),
            patch_bytes=(diagnostics.get("patch") or {}).get("bytes"),
            resolved=eval_info.get("resolved"),
            pass_rate=eval_info.get("pass_rate"),
        )
    )
    if diagnostics.get("adapter_error"):
        print(f"adapter_error: {diagnostics['adapter_error']}", file=sys.stderr)
    if diagnostics.get("reflection"):
        print(f"reflection: {diagnostics['reflection']['dir']}")
    print(f"diagnostics: {Path(diagnostics['run_dir']) / 'artifacts' / 'diagnostics.json'}")


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    parser = build_parser()
    args = parser.parse_args(argv)
    return run_pipeline(args)


if __name__ == "__main__":
    raise SystemExit(main())
