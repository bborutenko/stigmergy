"""Docker-backed execution backend, exercised against a fake ``docker`` CLI.

No test here needs a Docker daemon: a small Python script standing in for the
``docker`` executable records every invocation (argv and environment) and
behaves according to a JSON state file passed through the backend's explicit
``env`` mapping.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

import workspace.docker_exec as docker_exec_module
from workspace.docker_exec import DockerEnvironmentError, DockerExecBackend

_FAKE_DOCKER_SOURCE = r'''
import json
import os
import sys
import time

with open(os.environ["FAKE_DOCKER_STATE"], encoding="utf-8") as fh:
    state = json.load(fh)

log_path = state.get("log")


def emit(extra=None):
    if not log_path:
        return
    payload = {"argv": list(sys.argv), "env": dict(os.environ)}
    if extra:
        payload.update(extra)
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload) + "\n")


args = sys.argv[1:]
if not args:
    emit()
    sys.exit(1)

cmd = args[0]

if cmd == "version":
    emit()
    if state.get("fail_version"):
        sys.stderr.write(state.get("version_stderr", "Cannot connect to the Docker daemon\n"))
        sys.exit(1)
    print("Docker version 27.0.0, build fake")
    sys.exit(0)

if cmd == "inspect":
    emit()
    if state.get("fail_inspect"):
        sys.stderr.write(state.get("inspect_stderr", "Error: No such container\n"))
        sys.exit(1)
    print(json.dumps(state["inspect"]))
    sys.exit(0)

if cmd == "exec":
    rest = args[1:]
    workdir = None
    if rest[:1] == ["--workdir"]:
        workdir = rest[1]
        rest = rest[2:]
    container = rest[0] if rest else ""
    inner = rest[1:]

    if inner[:1] == ["cat"]:
        path = inner[1] if len(inner) > 1 else ""
        root = state.get("host_root")
        wd = state.get("workdir", "/testbed")
        if root and path.startswith(wd + "/"):
            host_path = os.path.join(root, path[len(wd) + 1:])
        else:
            host_path = path
        exists = os.path.exists(host_path)
        emit({"probe_path": host_path, "probe_exists": exists})
        if state.get("fail_cat"):
            sys.stderr.write("cat: permission denied\n")
            sys.exit(1)
        if state.get("cat_output") is not None:
            sys.stdout.write(state["cat_output"])
            sys.exit(0)
        try:
            with open(host_path, encoding="utf-8") as fh:
                sys.stdout.write(fh.read())
        except OSError:
            sys.stderr.write("cat: no such file\n")
            sys.exit(1)
        sys.exit(0)

    if inner[:1] == ["timeout"] and inner[1:2] == ["--version"]:
        emit()
        if state.get("fail_timeout_version"):
            sys.stderr.write("timeout: not found\n")
            sys.exit(127)
        if state.get("timeout_version_output") is not None:
            sys.stdout.write(state["timeout_version_output"])
        else:
            print("timeout (GNU coreutils) 9.4")
        sys.exit(0)

    if inner == ["sh", "-c", "command -v bash || true"]:
        emit({"kind": "bash_probe"})
        rc = int(state.get("bash_probe_exit", 1 if state.get("fail_bash_probe") else 0))
        if rc != 0:
            sys.stderr.write(state.get("bash_probe_stderr", "docker exec failed\n"))
            sys.exit(rc)
        sys.stdout.write(state.get("bash_output", "/bin/bash\n"))
        sys.exit(0)

    emit()
    mode = state.get("exec_mode", "exit")
    if mode == "sleep":
        sys.stdout.write(state.get("exec_out", ""))
        sys.stdout.flush()
        sys.stderr.write(state.get("exec_err", ""))
        sys.stderr.flush()
        time.sleep(state.get("sleep_s", 10))
        sys.exit(0)
    sys.stdout.write(state.get("exec_out", ""))
    sys.stderr.write(state.get("exec_err", ""))
    sys.exit(state.get("exec_exit", 0))

emit()
sys.exit(0)
'''


def _inspect_json(
    host_root: Path,
    workdir: str = "/testbed",
    *,
    running: bool = True,
    mounts: list[dict[str, Any]] | None = None,
    source: Path | None = None,
) -> list[dict[str, Any]]:
    if mounts is None:
        mounts = [
            {
                "Type": "bind",
                "Source": str(source if source is not None else host_root),
                "Destination": workdir,
            }
        ]
    return [
        {
            "State": {
                "Running": running,
                "Status": "running" if running else "exited",
            },
            "Mounts": mounts,
        }
    ]


def _prepare(
    tmp_path: Path,
    *,
    workdir: str = "/testbed",
    state_workdir: str | None = None,
    state_overrides: dict[str, Any] | None = None,
) -> tuple[Path, Path, Path, Path]:
    root = tmp_path / "workspace"
    root.mkdir(parents=True, exist_ok=True)
    effective_workdir = state_workdir or workdir
    state: dict[str, Any] = {
        "host_root": str(root),
        "workdir": effective_workdir,
        "inspect": _inspect_json(root, effective_workdir),
        "exec_mode": "exit",
        "exec_out": "",
        "exec_err": "",
        "exec_exit": 0,
        "sleep_s": 10,
        "bash_output": "/bin/bash\n",
    }
    if state_overrides:
        state.update(state_overrides)
    state_path = tmp_path / "fake_docker_state.json"
    log_path = tmp_path / "fake_docker_log.jsonl"
    state["log"] = str(log_path)
    state_path.write_text(json.dumps(state), encoding="utf-8")

    docker = tmp_path / "docker"
    docker.write_text(f"#!{sys.executable}\n{_FAKE_DOCKER_SOURCE}", encoding="utf-8")
    docker.chmod(0o755)
    return root, docker, state_path, log_path


def _connect(
    root: Path,
    docker: Path,
    state_path: Path,
    *,
    workdir: str = "/testbed",
    container: str = "c1",
    timeout: int = 120,
    max_output_bytes: int = 100_000,
    extra_env: dict[str, str] | None = None,
) -> DockerExecBackend:
    env = {"FAKE_DOCKER_STATE": str(state_path)}
    if extra_env:
        env.update(extra_env)
    return DockerExecBackend(
        root_dir=root,
        container=container,
        workdir=workdir,
        timeout=timeout,
        max_output_bytes=max_output_bytes,
        docker_binary=str(docker),
        env=env,
    )


def _log_entries(log_path: Path) -> list[dict[str, Any]]:
    if not log_path.exists():
        return []
    return [
        json.loads(line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _exec_commands(log_path: Path) -> list[dict[str, Any]]:
    """Entries for real command executions (``timeout -k ... shell ...``)."""
    return [
        entry
        for entry in _log_entries(log_path)
        if len(entry["argv"]) > 1
        and entry["argv"][1] == "exec"
        and "-k" in entry["argv"]
    ]


# ----- startup checks -----


def test_startup_fails_when_docker_version_fails(tmp_path: Path) -> None:
    root, docker, state_path, _ = _prepare(
        tmp_path, state_overrides={"fail_version": True}
    )

    with pytest.raises(DockerEnvironmentError, match="not reachable"):
        _connect(root, docker, state_path)


def test_startup_fails_when_container_inspect_fails(tmp_path: Path) -> None:
    root, docker, state_path, _ = _prepare(
        tmp_path, state_overrides={"fail_inspect": True}
    )

    with pytest.raises(DockerEnvironmentError, match="does not exist"):
        _connect(root, docker, state_path)


def test_startup_fails_when_container_is_not_running(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    _, docker, state_path, _ = _prepare(
        tmp_path,
        state_overrides={"inspect": _inspect_json(root, running=False)},
    )

    with pytest.raises(DockerEnvironmentError, match="not running"):
        _connect(root, docker, state_path)


def test_startup_fails_when_container_has_no_bind_mount(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    _, docker, state_path, _ = _prepare(
        tmp_path, state_overrides={"inspect": _inspect_json(root, mounts=[])}
    )

    with pytest.raises(DockerEnvironmentError, match="no bind mount"):
        _connect(root, docker, state_path)


def test_startup_fails_when_bind_mount_has_wrong_destination(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    mounts = [
        {"Type": "bind", "Source": str(root), "Destination": "/somewhere-else"}
    ]
    _, docker, state_path, _ = _prepare(
        tmp_path, state_overrides={"inspect": _inspect_json(root, mounts=mounts)}
    )

    with pytest.raises(DockerEnvironmentError, match="no bind mount"):
        _connect(root, docker, state_path)


def test_startup_fails_when_bind_mount_has_wrong_source(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _, docker, state_path, _ = _prepare(
        tmp_path, state_overrides={"inspect": _inspect_json(root, source=elsewhere)}
    )

    with pytest.raises(DockerEnvironmentError, match="no bind mount"):
        _connect(root, docker, state_path)


def test_startup_fails_when_nonce_round_trip_returns_other_content(
    tmp_path: Path,
) -> None:
    root, docker, state_path, _ = _prepare(
        tmp_path, state_overrides={"cat_output": "not-the-nonce"}
    )

    with pytest.raises(DockerEnvironmentError, match="not visible"):
        _connect(root, docker, state_path)


def test_startup_fails_when_nonce_probe_exec_fails(tmp_path: Path) -> None:
    root, docker, state_path, _ = _prepare(
        tmp_path, state_overrides={"fail_cat": True}
    )

    with pytest.raises(DockerEnvironmentError, match="not visible"):
        _connect(root, docker, state_path)


def test_startup_fails_when_gnu_timeout_is_missing(tmp_path: Path) -> None:
    root, docker, state_path, _ = _prepare(
        tmp_path, state_overrides={"fail_timeout_version": True}
    )

    with pytest.raises(DockerEnvironmentError, match="timeout"):
        _connect(root, docker, state_path)


def test_startup_fails_when_timeout_is_not_gnu(tmp_path: Path) -> None:
    root, docker, state_path, _ = _prepare(
        tmp_path,
        state_overrides={"timeout_version_output": "timeout (busybox) 1.36\n"},
    )

    with pytest.raises(DockerEnvironmentError, match="timeout"):
        _connect(root, docker, state_path)


def test_probe_file_is_created_and_removed_on_success(tmp_path: Path) -> None:
    root, docker, state_path, log_path = _prepare(tmp_path)

    _connect(root, docker, state_path)

    assert list(root.glob(".stigmergy-docker-probe-*")) == []
    cat_entries = [e for e in _log_entries(log_path) if "probe_exists" in e]
    assert len(cat_entries) == 1
    assert cat_entries[0]["probe_exists"] is True
    assert cat_entries[0]["probe_path"].startswith(str(root))


def test_probe_file_is_removed_even_when_probe_exec_fails(tmp_path: Path) -> None:
    root, docker, state_path, log_path = _prepare(
        tmp_path, state_overrides={"fail_cat": True}
    )

    with pytest.raises(DockerEnvironmentError):
        _connect(root, docker, state_path)

    assert list(root.glob(".stigmergy-docker-probe-*")) == []
    cat_entries = [e for e in _log_entries(log_path) if "probe_exists" in e]
    assert len(cat_entries) == 1
    assert cat_entries[0]["probe_exists"] is True


def test_startup_checks_run_in_order(tmp_path: Path) -> None:
    root, docker, state_path, log_path = _prepare(tmp_path)

    _connect(root, docker, state_path)

    argvs = [entry["argv"][1:] for entry in _log_entries(log_path)]
    assert len(argvs) == 5
    assert argvs[0] == ["version"]
    assert argvs[1] == ["inspect", "c1"]
    assert argvs[2][:5] == ["exec", "--workdir", "/testbed", "c1", "cat"]
    assert argvs[2][5].startswith("/testbed/.stigmergy-docker-probe-")
    assert argvs[3] == ["exec", "c1", "timeout", "--version"]
    assert argvs[4] == [
        "exec",
        "--workdir",
        "/testbed",
        "c1",
        "sh",
        "-c",
        "command -v bash || true",
    ]


def test_shell_probe_selects_bash_when_present(tmp_path: Path) -> None:
    root, docker, state_path, _ = _prepare(
        tmp_path, state_overrides={"bash_output": "/bin/bash\n"}
    )

    backend = _connect(root, docker, state_path)

    assert backend.shell == "bash"


@pytest.mark.parametrize(
    "bash_output", ["/usr/bin/bash\n", "  /bin/bash  \n\n", "/bin/bash"]
)
def test_shell_probe_strips_whitespace_before_deciding(
    tmp_path: Path, bash_output: str
) -> None:
    root, docker, state_path, _ = _prepare(
        tmp_path, state_overrides={"bash_output": bash_output}
    )

    backend = _connect(root, docker, state_path)

    assert backend.shell == "bash"


@pytest.mark.parametrize("bash_output", ["", "   \n\t\n"])
def test_shell_probe_selects_sh_on_empty_output(
    tmp_path: Path, bash_output: str
) -> None:
    root, docker, state_path, _ = _prepare(
        tmp_path, state_overrides={"bash_output": bash_output}
    )

    backend = _connect(root, docker, state_path)

    assert backend.shell == "sh"


def test_shell_probe_nonzero_exit_raises_environment_error(
    tmp_path: Path,
) -> None:
    root, docker, state_path, _ = _prepare(
        tmp_path, state_overrides={"fail_bash_probe": True}
    )

    with pytest.raises(DockerEnvironmentError, match="bash"):
        _connect(root, docker, state_path)


def test_shell_probe_exit_code_raises_environment_error(tmp_path: Path) -> None:
    root, docker, state_path, _ = _prepare(
        tmp_path,
        state_overrides={"bash_probe_exit": 137, "bash_probe_stderr": "killed\n"},
    )

    with pytest.raises(DockerEnvironmentError, match="killed"):
        _connect(root, docker, state_path)


def test_workdir_is_normalized_to_a_single_leading_slash(tmp_path: Path) -> None:
    root, docker, state_path, _ = _prepare(
        tmp_path, workdir="//testbed", state_workdir="/testbed"
    )

    backend = _connect(root, docker, state_path, workdir="//testbed")

    assert backend.workdir == "/testbed"


# ----- execute() -----


def test_execute_invokes_docker_with_exact_argv_when_bash_present(
    tmp_path: Path,
) -> None:
    root, docker, state_path, log_path = _prepare(
        tmp_path,
        state_overrides={"bash_output": "/bin/bash\n", "exec_out": "hi\n"},
    )
    backend = _connect(root, docker, state_path)

    assert backend.shell == "bash"
    response = backend.execute("echo hi")

    assert response.exit_code == 0
    assert response.output == "hi\n"
    commands = _exec_commands(log_path)
    assert len(commands) == 1
    assert commands[0]["argv"] == [
        str(docker),
        "exec",
        "--workdir",
        "/testbed",
        "c1",
        "timeout",
        "-k",
        "5s",
        "120",
        "bash",
        "-lc",
        "echo hi",
    ]


def test_execute_invokes_docker_with_exact_argv_when_bash_missing(
    tmp_path: Path,
) -> None:
    root, docker, state_path, log_path = _prepare(
        tmp_path,
        state_overrides={"bash_output": "", "exec_out": "hi\n"},
    )
    backend = _connect(root, docker, state_path)

    assert backend.shell == "sh"
    response = backend.execute("echo hi")

    assert response.exit_code == 0
    assert response.output == "hi\n"
    commands = _exec_commands(log_path)
    assert len(commands) == 1
    assert commands[0]["argv"] == [
        str(docker),
        "exec",
        "--workdir",
        "/testbed",
        "c1",
        "timeout",
        "-k",
        "5s",
        "120",
        "sh",
        "-c",
        "echo hi",
    ]


@pytest.mark.parametrize(
    ("shell_name", "bash_output"),
    [("bash", "/bin/bash\n"), ("sh", "")],
)
def test_execute_scrubs_host_env_but_honors_explicit_overrides(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shell_name: str,
    bash_output: str,
) -> None:
    monkeypatch.setenv("API_KEY", "secret")
    monkeypatch.setenv("DOCKER_HOST", "unix:///fake/docker.sock")
    root, docker, state_path, log_path = _prepare(
        tmp_path, state_overrides={"bash_output": bash_output}
    )
    backend = _connect(root, docker, state_path, extra_env={"FOO": "bar"})

    assert backend.shell == shell_name
    backend.execute("echo hi")

    commands = _exec_commands(log_path)
    assert len(commands) == 1
    env = commands[0]["env"]
    assert "API_KEY" not in env
    assert env.get("DOCKER_HOST") == "unix:///fake/docker.sock"
    assert env.get("FOO") == "bar"


def test_container_workdir_paths_alias_workspace_relative_paths(
    tmp_path: Path,
) -> None:
    root, docker, state_path, _ = _prepare(tmp_path)
    backend = _connect(root, docker, state_path)

    write = backend.write("/testbed/foo.py", "x")
    assert write.error is None
    assert (root / "foo.py").read_text(encoding="utf-8") == "x"
    read = backend.read("foo.py")
    assert read.error is None
    assert read.file_data["content"] == "x"

    write2 = backend.write("bar.py", "y")
    assert write2.error is None
    read2 = backend.read("/testbed/bar.py")
    assert read2.error is None
    assert read2.file_data["content"] == "y"


def test_ls_and_read_on_container_workdir_map_to_workspace_root(
    tmp_path: Path,
) -> None:
    root, docker, state_path, _ = _prepare(tmp_path)
    (root / "alpha.txt").write_text("a", encoding="utf-8")
    backend = _connect(root, docker, state_path)

    listing = backend.ls("/testbed")
    assert listing.error is None
    assert [entry["path"] for entry in listing.entries] == ["/alpha.txt"]

    # ``/testbed`` itself is the root directory: reading it as a file reports a
    # missing file rather than an unrelated path or a traversal error.
    read = backend.read("/testbed")
    assert read.error is not None
    assert "not found" in read.error


def test_container_workdir_path_traversal_is_blocked(tmp_path: Path) -> None:
    root, docker, state_path, _ = _prepare(tmp_path)
    backend = _connect(root, docker, state_path)

    with pytest.raises(ValueError, match="traversal"):
        backend.read("/testbed/../x")


@pytest.mark.parametrize(
    ("shell_name", "bash_output"),
    [("bash", "/bin/bash\n"), ("sh", "")],
)
def test_nonzero_exit_reports_exit_code_and_stderr(
    tmp_path: Path, shell_name: str, bash_output: str
) -> None:
    root, docker, state_path, _ = _prepare(
        tmp_path,
        state_overrides={
            "bash_output": bash_output,
            "exec_out": "partial stdout\n",
            "exec_err": "boom\n",
            "exec_exit": 3,
        },
    )
    backend = _connect(root, docker, state_path)

    assert backend.shell == shell_name
    response = backend.execute("false")

    assert response.exit_code == 3
    assert "Exit code: 3" in response.output
    assert "[stderr] boom" in response.output
    assert "partial stdout" in response.output


@pytest.mark.parametrize("command", ["", None, 123])
def test_empty_or_invalid_command_returns_error_without_invoking_docker(
    tmp_path: Path, command: object
) -> None:
    root, docker, state_path, log_path = _prepare(tmp_path)
    backend = _connect(root, docker, state_path)

    response = backend.execute(command)  # type: ignore[arg-type]

    assert response.exit_code == 1
    assert response.output == "Error: Command must be a non-empty string."
    assert _exec_commands(log_path) == []


@pytest.mark.parametrize("value", [0, -1])
def test_execute_rejects_non_positive_timeout(tmp_path: Path, value: int) -> None:
    root, docker, state_path, _ = _prepare(tmp_path)
    backend = _connect(root, docker, state_path)

    with pytest.raises(ValueError, match="timeout"):
        backend.execute("echo hi", timeout=value)


@pytest.mark.parametrize(
    ("shell_name", "bash_output"),
    [("bash", "/bin/bash\n"), ("sh", "")],
)
def test_in_container_timeout_reports_124_with_partial_output(
    tmp_path: Path, shell_name: str, bash_output: str
) -> None:
    root, docker, state_path, _ = _prepare(
        tmp_path,
        state_overrides={
            "bash_output": bash_output,
            "exec_out": "partial before timeout\n",
            "exec_exit": 124,
        },
    )
    backend = _connect(root, docker, state_path, timeout=7)

    assert backend.shell == shell_name
    response = backend.execute("sleep 100")

    assert response.exit_code == 124
    assert "Command timed out after 7 seconds" in response.output
    assert "partial before timeout" in response.output


def test_host_fallback_timeout_kills_process_group_and_truncates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Avoid waiting the production 10s host grace period.
    monkeypatch.setattr(docker_exec_module, "_HOST_TIMEOUT_GRACE_S", 0)
    root, docker, state_path, log_path = _prepare(
        tmp_path,
        state_overrides={
            "exec_mode": "sleep",
            "exec_out": "x" * 100,
            "sleep_s": 10,
        },
    )
    backend = _connect(
        root, docker, state_path, timeout=1, max_output_bytes=16
    )

    response = backend.execute("sleep 100")

    assert response.exit_code == 124
    assert "Command timed out after 1 seconds" in response.output
    assert "xxx" in response.output
    assert "Output truncated at 16 bytes." in response.output
    assert response.truncated is True
    assert len(_exec_commands(log_path)) == 1


@pytest.mark.parametrize(
    ("shell_name", "bash_output"),
    [("bash", "/bin/bash\n"), ("sh", "")],
)
def test_output_over_limit_is_truncated_with_marker(
    tmp_path: Path, shell_name: str, bash_output: str
) -> None:
    root, docker, state_path, _ = _prepare(
        tmp_path,
        state_overrides={"bash_output": bash_output, "exec_out": "x" * 50},
    )
    backend = _connect(root, docker, state_path, max_output_bytes=10)

    assert backend.shell == shell_name
    response = backend.execute("echo x")

    assert response.exit_code == 0
    assert response.truncated is True
    assert response.output.endswith("... Output truncated at 10 bytes.")


@pytest.mark.parametrize(
    ("shell_name", "bash_output"),
    [("bash", "/bin/bash\n"), ("sh", "")],
)
def test_empty_output_is_rendered_as_no_output(
    tmp_path: Path, shell_name: str, bash_output: str
) -> None:
    root, docker, state_path, _ = _prepare(
        tmp_path, state_overrides={"bash_output": bash_output}
    )
    backend = _connect(root, docker, state_path)

    assert backend.shell == shell_name
    response = backend.execute("true")

    assert response.exit_code == 0
    assert response.output == "<no output>"
    assert response.truncated is False


@pytest.mark.parametrize(
    ("shell_name", "bash_output"),
    [("bash", "/bin/bash\n"), ("sh", "")],
)
def test_aexecute_matches_execute(
    tmp_path: Path, shell_name: str, bash_output: str
) -> None:
    root, docker, state_path, _ = _prepare(
        tmp_path,
        state_overrides={"bash_output": bash_output, "exec_out": "async hi\n"},
    )
    backend = _connect(root, docker, state_path)

    assert backend.shell == shell_name
    sync_response = backend.execute("echo hi")
    async_response = asyncio.run(backend.aexecute("echo hi"))

    assert async_response.exit_code == sync_response.exit_code
    assert async_response.output == sync_response.output
    assert async_response.truncated == sync_response.truncated


def test_missing_docker_binary_returns_127_response(tmp_path: Path) -> None:
    root, docker, state_path, _ = _prepare(tmp_path)
    backend = _connect(root, docker, state_path)
    docker.unlink()

    response = backend.execute("echo hi")

    assert response.exit_code == 127
    assert "Error executing command in Docker container" in response.output
    assert response.truncated is False


def test_constructor_rejects_invalid_timeout_and_container(tmp_path: Path) -> None:
    root, docker, state_path, _ = _prepare(tmp_path)

    with pytest.raises(ValueError, match="timeout"):
        _connect(root, docker, state_path, timeout=0)
    with pytest.raises(ValueError, match="container"):
        _connect(root, docker, state_path, container="   ")
