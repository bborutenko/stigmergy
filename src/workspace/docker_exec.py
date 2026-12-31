"""Docker-backed shell execution with host filesystem file tools.

The agent's file tools (read/write/edit/ls/glob/grep/delete) stay on the host
filesystem rooted at ``root_dir``. Only shell execution is redirected into a
running Docker container whose working directory is a bind mount of that same
``root_dir``. Because the container sees the workspace at its ``workdir``
(``/testbed`` by default), a file-tool path under that workdir is aliased to
the same host file as the workspace-relative path (``/testbed/foo.py`` and
``foo.py`` are the same file).

No host shell is involved: every Docker invocation is an argument list passed
to ``subprocess``. Startup checks fail closed with
:class:`DockerEnvironmentError` when the CLI, daemon, container, bind mount,
nonce round-trip or GNU ``timeout`` binary cannot be verified.

Shell commands run in the container's login shell (``bash -lc``) when bash is
available, so profile/.bashrc setup such as ``conda activate testbed`` is
active. Containers without bash fall back to ``sh -c``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import posixpath
import signal
import subprocess
import uuid
from pathlib import Path

from deepagents.backends.filesystem import FilesystemBackend
from deepagents.backends.protocol import ExecuteResponse, SandboxBackendProtocol

logger = logging.getLogger(__name__)

# Host environment variables passed to the Docker CLI. The CLI needs these to
# locate itself and reach the daemon; nothing here is a secret. The container
# keeps its own image environment (we never forward host env with ``-e``).
_DOCKER_ENV_WHITELIST: tuple[str, ...] = (
    "PATH",
    "HOME",
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_CONFIG",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CERT_PATH",
    "DOCKER_API_VERSION",
    "XDG_RUNTIME_DIR",
    "TMPDIR",
    "SSH_AUTH_SOCK",
)

# Startup checks are short, local Docker calls.
_STARTUP_TIMEOUT_S = 15
# Extra host-side patience over the in-container GNU timeout before the host
# kills the Docker CLI process group. GNU timeout's ``-k 5s`` fires first.
_HOST_TIMEOUT_GRACE_S = 10
_TIMEOUT_KILL_AFTER_S = 5
_PROCESS_REAP_TIMEOUT_S = 5


class DockerEnvironmentError(Exception):
    """The configured Docker execution environment failed a startup check."""


def _normalize_workdir(workdir: str) -> str:
    """Validate and normalize the container working directory (POSIX)."""
    if not isinstance(workdir, str) or not workdir:
        msg = "Docker workdir must be a non-empty absolute POSIX path"
        raise ValueError(msg)
    if "\\" in workdir:
        msg = f"Docker workdir must be a POSIX path, got {workdir!r}"
        raise ValueError(msg)
    if not workdir.startswith("/"):
        msg = f"Docker workdir must be an absolute path, got {workdir!r}"
        raise ValueError(msg)
    if ".." in workdir.split("/"):
        msg = f"Docker workdir must not contain '..', got {workdir!r}"
        raise ValueError(msg)
    normalized = posixpath.normpath(workdir)
    if normalized.strip("/") == "":
        msg = "Docker workdir must not be the filesystem root '/'"
        raise ValueError(msg)
    # Collapse a leading double slash ('//testbed' -> '/testbed') so path
    # prefix matching is exact.
    normalized = "/" + normalized.lstrip("/")
    return normalized


class DockerExecBackend(FilesystemBackend, SandboxBackendProtocol):
    """Filesystem file tools on the host, shell execution in a Docker container.

    Commands run through ``bash -lc`` (a login shell, so the container's
    profile/``.bashrc`` — for example ``conda activate testbed`` — is active)
    when bash is present in the container, falling back to ``sh -c`` otherwise.
    """

    def __init__(
        self,
        root_dir: str | Path | None = None,
        *,
        container: str,
        workdir: str = "/testbed",
        timeout: int = 120,
        max_output_bytes: int = 100_000,
        docker_binary: str = "docker",
        env: dict[str, str] | None = None,
    ) -> None:
        if timeout <= 0:
            msg = f"timeout must be positive, got {timeout}"
            raise ValueError(msg)
        if not isinstance(container, str) or not container.strip():
            msg = "container must be a non-empty container name"
            raise ValueError(msg)
        if max_output_bytes <= 0:
            msg = f"max_output_bytes must be positive, got {max_output_bytes}"
            raise ValueError(msg)

        super().__init__(
            root_dir=root_dir,
            virtual_mode=True,
            max_file_size_mb=10,
        )

        self._container = container.strip()
        self._workdir = _normalize_workdir(workdir)
        self._default_timeout = timeout
        self._max_output_bytes = max_output_bytes
        self._docker_binary = docker_binary
        self._sandbox_id = f"docker-{uuid.uuid4().hex[:8]}"
        self._shell = "sh"

        # Only whitelisted host variables reach the Docker CLI. Explicitly
        # supplied overrides win (used by tests to point at a fake docker).
        docker_env = {
            key: value
            for key, value in os.environ.items()
            if key in _DOCKER_ENV_WHITELIST
        }
        if env:
            docker_env.update(env)
        self._docker_env = docker_env

        self._run_startup_checks()

    @property
    def id(self) -> str:
        """Unique identifier for this backend instance."""
        return self._sandbox_id

    @property
    def workdir(self) -> str:
        """The normalized container working directory."""
        return self._workdir

    @property
    def shell(self) -> str:
        """The shell used for commands: ``"bash"`` (login) or ``"sh"``."""
        return self._shell

    # ------------------------------------------------------------------ startup

    def _startup_command(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        """Run a Docker CLI command for startup checks, failing closed."""
        try:
            return subprocess.run(  # noqa: S603
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                env=self._docker_env,
                timeout=_STARTUP_TIMEOUT_S,
                check=False,
            )
        except FileNotFoundError as e:
            msg = f"Docker CLI not found ({self._docker_binary!r}): {e}"
            raise DockerEnvironmentError(msg) from e
        except subprocess.TimeoutExpired as e:
            msg = f"Docker command timed out after {_STARTUP_TIMEOUT_S}s: {args[:2]}"
            raise DockerEnvironmentError(msg) from e
        except OSError as e:
            msg = f"Failed to run Docker command {args[:2]}: {e}"
            raise DockerEnvironmentError(msg) from e

    @staticmethod
    def _detail(proc: subprocess.CompletedProcess[str]) -> str:
        text = (proc.stderr or "").strip() or (proc.stdout or "").strip()
        return text[:500] if text else f"exit code {proc.returncode}"

    def _run_startup_checks(self) -> None:
        """Verify Docker, container, mount, nonce, timeout, then shell choice.

        Order: CLI/daemon reachable → container running with bind mount →
        nonce round-trip → GNU ``timeout`` → ``bash`` probe (for ``-lc``).
        """
        self._check_docker_reachable()
        self._check_container_and_mount()
        self._check_nonce_round_trip()
        self._check_gnu_timeout()
        self._detect_shell()

    def _check_docker_reachable(self) -> None:
        proc = self._startup_command([self._docker_binary, "version"])
        if proc.returncode != 0:
            msg = (
                "Docker CLI/daemon is not reachable: "
                f"{self._detail(proc)}"
            )
            raise DockerEnvironmentError(msg)

    def _check_container_and_mount(self) -> None:
        proc = self._startup_command(
            [self._docker_binary, "inspect", self._container]
        )
        if proc.returncode != 0:
            msg = (
                f"Container {self._container!r} does not exist or cannot be "
                f"inspected: {self._detail(proc)}"
            )
            raise DockerEnvironmentError(msg)
        try:
            data = json.loads(proc.stdout)
            info = data[0]
        except (json.JSONDecodeError, IndexError, KeyError, TypeError) as e:
            msg = (
                f"Could not parse 'docker inspect {self._container}': {e}"
            )
            raise DockerEnvironmentError(msg) from e

        state = info.get("State") if isinstance(info, dict) else None
        if not isinstance(state, dict) or not state.get("Running"):
            status = state.get("Status") if isinstance(state, dict) else None
            msg = (
                f"Container {self._container!r} is not running "
                f"(status={status!r})"
            )
            raise DockerEnvironmentError(msg)

        mounts = info.get("Mounts") if isinstance(info, dict) else None
        mount_found = False
        if isinstance(mounts, list):
            for mount in mounts:
                if not isinstance(mount, dict):
                    continue
                if mount.get("Type") != "bind":
                    continue
                destination = mount.get("Destination")
                source = mount.get("Source")
                if not isinstance(destination, str) or not isinstance(source, str):
                    continue
                if posixpath.normpath(destination) != self._workdir:
                    continue
                try:
                    resolved_source = Path(source).resolve()
                except OSError:
                    continue
                if resolved_source == self.cwd:
                    mount_found = True
                    break
        if not mount_found:
            msg = (
                f"Container {self._container!r} has no bind mount from "
                f"{self.cwd} to {self._workdir!r}"
            )
            raise DockerEnvironmentError(msg)

    def _check_nonce_round_trip(self) -> None:
        nonce = uuid.uuid4().hex
        name = f".stigmergy-docker-probe-{nonce}.txt"
        host_path = self.cwd / name
        container_path = posixpath.join(self._workdir, name)
        try:
            try:
                host_path.write_text(nonce, encoding="utf-8")
            except OSError as e:
                msg = f"Could not write Docker probe file under {self.cwd}: {e}"
                raise DockerEnvironmentError(msg) from e
            proc = self._startup_command(
                [
                    self._docker_binary,
                    "exec",
                    "--workdir",
                    self._workdir,
                    self._container,
                    "cat",
                    container_path,
                ]
            )
            if proc.returncode != 0 or nonce not in (proc.stdout or ""):
                msg = (
                    f"Workspace mount is not visible in container "
                    f"{self._container!r} at {container_path!r}: "
                    f"{self._detail(proc)}"
                )
                raise DockerEnvironmentError(msg)
        finally:
            try:
                host_path.unlink(missing_ok=True)
            except OSError:
                logger.debug("Could not remove Docker probe file %s", host_path, exc_info=True)

    def _check_gnu_timeout(self) -> None:
        proc = self._startup_command(
            [
                self._docker_binary,
                "exec",
                self._container,
                "timeout",
                "--version",
            ]
        )
        combined = f"{proc.stdout or ''}\n{proc.stderr or ''}".lower()
        if proc.returncode != 0 or "gnu" not in combined:
            msg = (
                f"GNU 'timeout' is not available in container "
                f"{self._container!r}: {self._detail(proc)}"
            )
            raise DockerEnvironmentError(msg)

    def _detect_shell(self) -> None:
        """Pick ``bash`` (login shell) if present in the container, else ``sh``.

        ``command -v bash || true`` exits 0 whenever ``sh`` itself ran, so a
        non-zero exit means ``docker exec`` failed (daemon/container/exec
        problem) and is reported as :class:`DockerEnvironmentError`. Empty
        output means bash is not installed and ``sh -c`` is used.
        """
        proc = self._startup_command(
            [
                self._docker_binary,
                "exec",
                "--workdir",
                self._workdir,
                self._container,
                "sh",
                "-c",
                "command -v bash || true",
            ]
        )
        if proc.returncode != 0:
            msg = (
                f"Could not probe for bash in container {self._container!r}: "
                f"{self._detail(proc)}"
            )
            raise DockerEnvironmentError(msg)
        self._shell = "bash" if (proc.stdout or "").strip() else "sh"

    # ------------------------------------------------------------------ paths

    def _map_container_path(self, key: str) -> str:
        """Alias paths under the container workdir to workspace-relative paths."""
        if not isinstance(key, str):
            return key
        if key == self._workdir:
            return "/"
        prefix = self._workdir + "/"
        if key.startswith(prefix):
            return "/" + key[len(prefix) :]
        return key

    def _resolve_path(self, key: str) -> Path:
        if self.virtual_mode:
            key = self._map_container_path(key)
        return super()._resolve_path(key)

    # --------------------------------------------------------------- execution

    def execute(
        self,
        command: str,
        *,
        timeout: int | None = None,
    ) -> ExecuteResponse:
        """Execute a shell command inside the configured Docker container."""
        if not command or not isinstance(command, str):
            return ExecuteResponse(
                output="Error: Command must be a non-empty string.",
                exit_code=1,
                truncated=False,
            )

        effective_timeout = timeout if timeout is not None else self._default_timeout
        if effective_timeout <= 0:
            msg = f"timeout must be positive, got {effective_timeout}"
            raise ValueError(msg)

        # bash -lc loads the container's profile/.bashrc (e.g. conda env);
        # sh -c is the fallback for images without bash.
        shell_args = (
            ["bash", "-lc", command]
            if self._shell == "bash"
            else ["sh", "-c", command]
        )
        args = [
            self._docker_binary,
            "exec",
            "--workdir",
            self._workdir,
            self._container,
            "timeout",
            "-k",
            f"{_TIMEOUT_KILL_AFTER_S}s",
            str(effective_timeout),
            *shell_args,
        ]

        try:
            process = subprocess.Popen(  # noqa: S603
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                env=self._docker_env,
                start_new_session=True,
            )
        except FileNotFoundError as e:
            return ExecuteResponse(
                output=f"Error executing command in Docker container: {e}",
                exit_code=127,
                truncated=False,
            )
        except OSError as e:
            return ExecuteResponse(
                output=f"Error executing command in Docker container ({type(e).__name__}): {e}",
                exit_code=1,
                truncated=False,
            )

        try:
            stdout, stderr = process.communicate(
                timeout=effective_timeout + _HOST_TIMEOUT_GRACE_S
            )
        except subprocess.TimeoutExpired as error:
            stdout, stderr = self._kill_process_group(process)
            if not stdout and not stderr:
                # Preserve anything already buffered by communicate().
                stdout = self._decode_partial(error.output)
                stderr = self._decode_partial(error.stderr)
            return self._timeout_response(
                stdout,
                stderr,
                effective_timeout,
                custom=timeout is not None,
            )

        returncode = process.returncode
        if returncode == 124:
            return self._timeout_response(
                stdout,
                stderr,
                effective_timeout,
                custom=timeout is not None,
            )

        output, truncated = self._combine_output(stdout, stderr)
        if returncode != 0:
            output = f"{output.rstrip()}\n\nExit code: {returncode}"
        return ExecuteResponse(
            output=output,
            exit_code=returncode,
            truncated=truncated,
        )

    async def aexecute(
        self,
        command: str,
        *,
        timeout: int | None = None,  # noqa: ASYNC109 - forwarded command timeout.
    ) -> ExecuteResponse:
        """Execute a shell command in the container without blocking the loop."""
        return await asyncio.to_thread(self.execute, command, timeout=timeout)

    @staticmethod
    def _decode_partial(data: bytes | str | None) -> str:
        if not data:
            return ""
        if isinstance(data, str):
            return data
        return data.decode("utf-8", errors="replace")

    @staticmethod
    def _kill_process_group(
        process: subprocess.Popen[str],
    ) -> tuple[str, str]:
        """Kill the Docker CLI process group and drain captured output."""
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            logger.debug("Docker exec process %s had already exited", process.pid)
        except OSError:
            logger.warning(
                "Failed to kill Docker exec process group %s",
                process.pid,
                exc_info=True,
            )
            try:
                process.kill()
            except OSError:
                pass
        try:
            stdout, stderr = process.communicate(timeout=_PROCESS_REAP_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except OSError:
                pass
            try:
                stdout, stderr = process.communicate(timeout=1)
            except subprocess.TimeoutExpired:
                stdout, stderr = None, None
            except (OSError, ValueError):
                stdout, stderr = None, None
            if stdout is None:
                stdout = ""
            if stderr is None:
                stderr = ""
        except (OSError, ValueError):
            return "", ""
        return stdout or "", stderr or ""

    def _combine_output(
        self, stdout: str | None, stderr: str | None
    ) -> tuple[str, bool]:
        """Merge stdout/stderr and apply the output byte limit."""
        output_parts: list[str] = []
        if stdout:
            output_parts.append(stdout)
        if stderr:
            output_parts.extend(
                f"[stderr] {line}" for line in stderr.strip().split("\n")
            )
        output = "\n".join(output_parts) if output_parts else "<no output>"
        output_bytes = output.encode("utf-8")
        if len(output_bytes) > self._max_output_bytes:
            output = output_bytes[: self._max_output_bytes].decode(
                "utf-8", errors="ignore"
            )
            return (
                f"{output}\n\n... Output truncated at {self._max_output_bytes} bytes.",
                True,
            )
        return output, False

    def _timeout_response(
        self,
        stdout: str,
        stderr: str,
        effective_timeout: int,
        *,
        custom: bool,
    ) -> ExecuteResponse:
        if custom:
            msg = (
                f"Error: Command timed out after {effective_timeout} seconds "
                "(custom timeout). The command may be stuck or require more time."
            )
        else:
            msg = (
                f"Error: Command timed out after {effective_timeout} seconds. "
                "For long-running commands, re-run using the timeout parameter."
            )
        truncated = False
        if stdout or stderr:
            partial, truncated = self._combine_output(stdout, stderr)
            msg = f"{msg}\n\nOutput before the timeout:\n{partial}"
        return ExecuteResponse(output=msg, exit_code=124, truncated=truncated)


__all__ = ["DockerEnvironmentError", "DockerExecBackend"]
