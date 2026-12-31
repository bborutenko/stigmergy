"""Invoke Stigmergy's MCP 'run' tool over stdio for a FeatureBench workspace.

Runs under the repository's Python 3.14 environment (via
``uv run --project <repo> --no-sync python``). It starts the Stigmergy MCP
server as a child process pointed at the task workspace and Docker container,
calls the single ``run`` tool with the task's goal, and records the result in
the artifacts directory.

This script never prints or persists the host environment; model credentials
stay in the host process environment and are inherited by the MCP server.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

DEFAULT_OVERALL_TIMEOUT_S = 3600


class InvokeError(Exception):
    """A setup or MCP invocation failure with a user-facing message."""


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
        description="Call Stigmergy's MCP 'run' tool for one FeatureBench workspace."
    )
    parser.add_argument("--workspace", required=True, help="Absolute host workspace path")
    parser.add_argument("--container", required=True, help="Running Docker container name")
    parser.add_argument("--workdir", required=True, help="Container workdir (e.g. /testbed)")
    parser.add_argument(
        "--docker-timeout-s",
        type=_positive_int,
        required=True,
        help="Per-command timeout inside the container",
    )
    parser.add_argument("--goal-file", required=True, help="UTF-8 file holding the goal text")
    parser.add_argument("--artifacts-dir", required=True, help="Absolute artifacts directory")
    parser.add_argument(
        "--overall-timeout-s",
        type=_positive_int,
        default=DEFAULT_OVERALL_TIMEOUT_S,
        help="Overall timeout for the MCP invocation",
    )
    parser.add_argument(
        "--repo-root",
        default=None,
        help="Stigmergy repository root (defaults to two levels above this script)",
    )
    return parser


# --------------------------------------------------------------------- helpers


def build_server_env(
    base_env: dict[str, str] | os._Environ[str],
    *,
    workspace: Path,
    artifacts_dir: Path,
    container: str,
    workdir: str,
    docker_timeout_s: int,
) -> dict[str, str]:
    """Return the MCP server child environment (host env plus adapter overrides).

    The host environment is inherited so model credentials keep working inside
    the Stigmergy server process; they are never passed into the Docker
    container by this script.
    """
    env = dict(base_env)
    env.update(
        {
            "WORKSPACE_ROOT": str(workspace),
            "DB_PATH": str(artifacts_dir / "stigmergy.db"),
            "STIGMERGY_EXEC_BACKEND": "docker",
            "STIGMERGY_DOCKER_CONTAINER": container,
            "STIGMERGY_DOCKER_WORKDIR": workdir,
            "STIGMERGY_DOCKER_TIMEOUT_S": str(int(docker_timeout_s)),
        }
    )
    return env


def _block_to_dict(block: Any) -> dict[str, Any]:
    if hasattr(block, "model_dump"):
        data = block.model_dump(mode="json", exclude_none=True)
        return data if isinstance(data, dict) else {"value": data}
    if isinstance(block, dict):
        return block
    return {"value": str(block)}


def extract_content_text(blocks: list[dict[str, Any]]) -> str:
    texts = [
        block.get("text")
        for block in blocks
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    ]
    if not texts:
        texts = [
            block.get("text", "")
            for block in blocks
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        ]
    return "\n".join(text for text in texts if text)


def parse_result_payload(structured_content: Any, text: str) -> Any:
    """Prefer structuredContent; otherwise parse the text content as JSON."""
    if structured_content is not None:
        if isinstance(structured_content, str):
            try:
                return json.loads(structured_content)
            except json.JSONDecodeError:
                return structured_content
        return structured_content
    if text.strip():
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None
    return None


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


async def call_run_tool(
    *,
    repo_root: Path,
    server_env: dict[str, str],
    goal_text: str,
    server_stderr_path: Path,
) -> dict[str, Any]:
    """Connect to the MCP stdio server, initialize, and call the 'run' tool."""
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    server_params = StdioServerParameters(
        command=sys.executable,
        args=[str(repo_root / "src" / "main.py")],
        env=server_env,
        cwd=repo_root,
    )

    with server_stderr_path.open("a", encoding="utf-8") as errlog:
        async with stdio_client(server_params, errlog=errlog) as (
            read_stream,
            write_stream,
        ):
            async with ClientSession(
                read_stream,
                write_stream,
                read_timeout_seconds=None,
                validate_tool_results=False,
            ) as session:
                await session.initialize()
                result = await session.call_tool("run", {"goal": goal_text})

    content_blocks = [_block_to_dict(block) for block in (result.content or [])]
    text = extract_content_text(content_blocks)
    structured = getattr(result, "structured_content", None)
    return {
        "is_error": bool(getattr(result, "is_error", False)),
        "content": content_blocks,
        "text": text,
        "structured_content": structured,
        "result": parse_result_payload(structured, text),
    }


def _resolve_paths(args: argparse.Namespace) -> tuple[Path, Path, Path, str]:
    workspace = Path(args.workspace).expanduser().resolve()
    if not workspace.is_dir():
        raise InvokeError(f"workspace directory does not exist: {workspace}")
    artifacts_dir = Path(args.artifacts_dir).expanduser().resolve()
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    goal_path = Path(args.goal_file).expanduser()
    if not goal_path.is_file():
        raise InvokeError(f"goal file does not exist: {goal_path}")
    goal_text = goal_path.read_text(encoding="utf-8")
    if not goal_text.strip():
        raise InvokeError(f"goal file is empty: {goal_path}")
    repo_root = (
        Path(args.repo_root).expanduser().resolve()
        if args.repo_root
        else Path(__file__).resolve().parents[2]
    )
    if not (repo_root / "src" / "main.py").is_file():
        raise InvokeError(f"stigmergy MCP server not found under repo root: {repo_root}")
    if not args.workdir.startswith("/") or ".." in args.workdir.split("/"):
        raise InvokeError(f"invalid container workdir: {args.workdir!r}")
    return workspace, artifacts_dir, repo_root, goal_text


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    started = time.monotonic()

    try:
        workspace, artifacts_dir, repo_root, goal_text = _resolve_paths(args)
    except InvokeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    env = build_server_env(
        os.environ,
        workspace=workspace,
        artifacts_dir=artifacts_dir,
        container=args.container,
        workdir=args.workdir,
        docker_timeout_s=args.docker_timeout_s,
    )

    raw: dict[str, Any] = {
        "is_error": True,
        "content": [],
        "text": "",
        "structured_content": None,
        "error": None,
    }
    result_payload: Any = None
    error: str | None = None
    is_error = True

    try:
        outcome = asyncio.run(
            asyncio.wait_for(
                call_run_tool(
                    repo_root=repo_root,
                    server_env=env,
                    goal_text=goal_text,
                    server_stderr_path=artifacts_dir / "mcp_server.stderr.log",
                ),
                timeout=args.overall_timeout_s,
            )
        )
        raw = {
            "is_error": outcome["is_error"],
            "content": outcome["content"],
            "text": outcome["text"],
            "structured_content": outcome["structured_content"],
            "error": None,
        }
        result_payload = outcome["result"]
        is_error = bool(outcome["is_error"])
        if is_error:
            error = outcome["text"] or "MCP tool returned isError=true"
    except TimeoutError:
        error = f"MCP invocation timed out after {args.overall_timeout_s}s"
        raw["error"] = error
    except Exception as exc:  # noqa: BLE001 - recorded into artifacts
        error = f"{type(exc).__name__}: {exc}"
        raw["error"] = error

    duration_s = round(time.monotonic() - started, 3)
    ok = error is None and not is_error

    try:
        _write_json(artifacts_dir / "mcp_tool_raw.json", raw)
        _write_json(
            artifacts_dir / "mcp_result.json",
            {
                "ok": ok,
                "is_error": bool(is_error),
                "error": error,
                "result": result_payload,
                "duration_s": duration_s,
            },
        )
    except OSError as exc:
        print(f"error: failed to write MCP artifacts: {exc}", file=sys.stderr)
        return 1

    status = None
    if isinstance(result_payload, dict):
        status = result_payload.get("status")
    print(
        f"mcp_invoke ok={ok} is_error={is_error} duration_s={duration_s} status={status}"
    )
    if error:
        print(f"error: {error}", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
