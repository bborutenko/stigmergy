"""Run one authoring attempt in a child process with no network and no API key.

The sandbox owns everything around the generated file: it materialises the
workspace, scrubs the environment, starts ``workflow/launcher.py`` under a CPU
limit and a wall-clock timeout, and reads back the launcher's ``result.json``.
It never imports the generated code and never parses a traceback.

On macOS the child is wrapped in ``sandbox-exec`` with ``deny_network.sb``, so a
``socket()`` or ``connect()`` raised by authored code fails immediately. On a
platform where ``sandbox-exec`` is missing the command runs without that wrapper:
the child still has no API key and a scrubbed environment, but network isolation
is then *not* enforced. ``run_authoring`` cannot fail the run for a missing
``sandbox-exec``, so callers that need the guarantee must check availability
themselves.
"""

from __future__ import annotations

import json
import os
import resource
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from pydantic import BaseModel, ValidationError

from contracts import Diagnostic, GraphManifest, Plan
from workflow.errors import ErrorCode

_LAUNCHER = Path(__file__).resolve().parents[1] / "workflow" / "launcher.py"
_SANDBOX_PROFILE = Path(__file__).with_name("deny_network.sb")

_STDERR_TAIL = 2_000
_MESSAGE_LIMIT = 300
_GRAPH_LABEL = "graph.py"


class AuthoringResult(BaseModel):
    """Outcome of one authoring run, success or failure.

    ``ok`` is true only when the launcher wrote a manifest the parent could
    validate. ``exit_code`` is the child's exit status, or ``None`` when the
    parent had to kill the process group. ``stderr_tail`` is always a string, so
    a caller can show it without a null check.
    """

    ok: bool
    manifest: GraphManifest | None
    diagnostics: list[Diagnostic]
    exit_code: int | None
    timed_out: bool
    duration_ms: int
    stderr_tail: str


def run_authoring(
    *,
    source: str,
    plan: Plan,
    workspace: Path,
    timeout_s: float,
) -> AuthoringResult:
    """Author ``source`` against ``plan`` in ``workspace``, isolated and bounded.

    Never raises for an authoring failure: a syntax error, a crash, a timeout or
    an unwritable result file all come back as ``AuthoringResult`` with
    ``ok=False`` and diagnostics that say why.
    """
    workspace.mkdir(parents=True, exist_ok=True)
    graph_path = workspace / "graph.py"
    plan_path = workspace / "plan.json"
    result_path = workspace / "result.json"
    tmp_dir = workspace / "tmp"

    graph_path.write_text(source, encoding="utf-8")
    plan_path.write_text(plan.model_dump_json(), encoding="utf-8")
    tmp_dir.mkdir(parents=True, exist_ok=True)
    # A stale result from an earlier run in the same workspace would be read as
    # this run's outcome, so clear it before the child starts.
    result_path.unlink(missing_ok=True)

    command = [
        sys.executable,
        "-I",
        str(_LAUNCHER),
        str(graph_path),
        str(plan_path),
        str(result_path),
    ]
    if shutil.which("sandbox-exec") is not None:
        command = ["sandbox-exec", "-f", str(_SANDBOX_PROFILE), *command]

    environment = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(workspace),
        "TMPDIR": str(tmp_dir),
        "LANG": "en_US.UTF-8",
    }
    cpu_seconds = max(1, int(timeout_s))

    started = time.monotonic()
    try:
        process = subprocess.Popen(
            command,
            cwd=workspace,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
            preexec_fn=_cpu_limiter(cpu_seconds),
        )
    except OSError as error:
        return AuthoringResult(
            ok=False,
            manifest=None,
            diagnostics=[
                _diagnostic(
                    ErrorCode.E_RUNTIME,
                    f"could not start the authoring process: {error}",
                )
            ],
            exit_code=None,
            timed_out=False,
            duration_ms=_elapsed_ms(started),
            stderr_tail="",
        )

    timed_out = False
    try:
        _, stderr_bytes = process.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_group(process)
        try:
            _, stderr_bytes = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            # The group is unkillable for whatever reason; do not block the
            # caller forever on its pipes.
            stderr_bytes = b""

    duration_ms = _elapsed_ms(started)
    stderr_tail = _tail(stderr_bytes)

    if timed_out:
        return AuthoringResult(
            ok=False,
            manifest=None,
            diagnostics=[
                _diagnostic(
                    ErrorCode.E_TIMEOUT,
                    f"authoring exceeded {timeout_s:g}s and was killed; "
                    f"the graph likely blocks or loops",
                )
            ],
            exit_code=process.returncode,
            timed_out=True,
            duration_ms=duration_ms,
            stderr_tail=stderr_tail,
        )

    return _read_result(
        result_path=result_path,
        exit_code=process.returncode,
        duration_ms=duration_ms,
        stderr_tail=stderr_tail,
    )


def _read_result(
    *,
    result_path: Path,
    exit_code: int | None,
    duration_ms: int,
    stderr_tail: str,
) -> AuthoringResult:
    """Turn the launcher's result file, or its absence, into an ``AuthoringResult``."""
    if not result_path.is_file():
        return AuthoringResult(
            ok=False,
            manifest=None,
            diagnostics=[
                _diagnostic(
                    ErrorCode.E_RUNTIME,
                    f"the child wrote no result file (exit code {exit_code}): "
                    f"{_last_line(stderr_tail)}",
                )
            ],
            exit_code=exit_code,
            timed_out=False,
            duration_ms=duration_ms,
            stderr_tail=stderr_tail,
        )

    try:
        payload = json.loads(result_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError(f"result is a {type(payload).__name__}, not an object")
    except (OSError, ValueError) as error:
        return AuthoringResult(
            ok=False,
            manifest=None,
            diagnostics=[
                _diagnostic(
                    ErrorCode.E_RUNTIME,
                    f"the child's result file is unreadable: {error}",
                )
            ],
            exit_code=exit_code,
            timed_out=False,
            duration_ms=duration_ms,
            stderr_tail=stderr_tail,
        )

    if payload.get("ok") is not True:
        return AuthoringResult(
            ok=False,
            manifest=None,
            diagnostics=_parse_diagnostics(payload.get("diagnostics")),
            exit_code=exit_code,
            timed_out=False,
            duration_ms=duration_ms,
            stderr_tail=stderr_tail,
        )

    try:
        manifest = GraphManifest.model_validate(payload.get("manifest"))
    except ValidationError as error:
        return AuthoringResult(
            ok=False,
            manifest=None,
            diagnostics=[
                _diagnostic(
                    ErrorCode.E_RUNTIME,
                    f"the child's manifest does not match GraphManifest: "
                    f"{_first_error(error)}",
                )
            ],
            exit_code=exit_code,
            timed_out=False,
            duration_ms=duration_ms,
            stderr_tail=stderr_tail,
        )

    return AuthoringResult(
        ok=True,
        manifest=manifest,
        diagnostics=[],
        exit_code=exit_code,
        timed_out=False,
        duration_ms=duration_ms,
        stderr_tail=stderr_tail,
    )


def _parse_diagnostics(raw: object) -> list[Diagnostic]:
    """Validate the launcher's diagnostics, falling back to one ``E_RUNTIME``."""
    if not isinstance(raw, list) or not raw:
        return [_diagnostic(ErrorCode.E_RUNTIME, "the child reported failure without a diagnostic")]
    try:
        return [Diagnostic.model_validate(item) for item in raw]
    except ValidationError as error:
        return [
            _diagnostic(
                ErrorCode.E_RUNTIME,
                f"the child's diagnostic is malformed: {_first_error(error)}",
            )
        ]


def _cpu_limiter(cpu_seconds: int):
    """Build the ``preexec_fn`` that caps the child's CPU time.

    ``RLIMIT_CPU`` is a per-process limit the kernel enforces with ``SIGXCPU``.
    It is a backstop for a child that spins without consuming wall-clock in the
    way the parent measured; the wall-clock timeout is the primary bound.
    """

    def _limit() -> None:
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))

    return _limit


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    """Kill the child's whole process group, falling back to the child alone."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            process.kill()
        except ProcessLookupError:
            pass


def _diagnostic(code: ErrorCode, message: str) -> Diagnostic:
    if len(message) > _MESSAGE_LIMIT:
        message = message[: _MESSAGE_LIMIT - 1] + "…"
    return Diagnostic(code=str(code), message=message, path=_GRAPH_LABEL)


def _tail(raw: bytes) -> str:
    text = raw.decode("utf-8", errors="replace")
    return text[-_STDERR_TAIL:]


def _last_line(text: str) -> str:
    lines = [line for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else "(no stderr)"


def _first_error(error: ValidationError) -> str:
    """A one-line description of the first validation problem."""
    problems = error.errors()
    if not problems:
        return "validation failed"
    problem = problems[0]
    location = ".".join(str(part) for part in problem.get("loc", ()))
    message = str(problem.get("msg", "invalid"))
    return f"{location}: {message}" if location else message


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
