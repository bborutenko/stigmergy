"""Pure-helper tests for the MCP stdio invoker (stigmergy_mcp_invoke.py).

No test here starts the MCP server, needs the ``mcp`` package, or touches
Docker: only the env builder, payload parsers and path resolver are exercised.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest


# ------------------------------------------------------------- server env


def test_build_server_env_sets_adapter_overrides_and_preserves_host_env(
    invoke_module: Any, tmp_path: Path
) -> None:
    base_env = {
        "PATH": "/usr/bin:/bin",
        "OPENAI_API_KEY": "sk-test-secret",
        "HOME": "/home/tester",
    }
    workspace = tmp_path / "workspace"
    artifacts_dir = tmp_path / "artifacts"

    env = invoke_module.build_server_env(
        base_env,
        workspace=workspace,
        artifacts_dir=artifacts_dir,
        container="stigmergy-fb-abc123",
        workdir="/testbed",
        docker_timeout_s=120,
    )

    assert env["PATH"] == "/usr/bin:/bin"
    assert env["OPENAI_API_KEY"] == "sk-test-secret"
    assert env["HOME"] == "/home/tester"
    assert env["WORKSPACE_ROOT"] == str(workspace)
    assert env["DB_PATH"] == str(artifacts_dir / "stigmergy.db")
    assert env["STIGMERGY_EXEC_BACKEND"] == "docker"
    assert env["STIGMERGY_DOCKER_CONTAINER"] == "stigmergy-fb-abc123"
    assert env["STIGMERGY_DOCKER_WORKDIR"] == "/testbed"
    assert env["STIGMERGY_DOCKER_TIMEOUT_S"] == "120"
    # The caller's environment mapping must not be mutated.
    assert base_env == {
        "PATH": "/usr/bin:/bin",
        "OPENAI_API_KEY": "sk-test-secret",
        "HOME": "/home/tester",
    }


def test_build_server_env_overrides_preexisting_adapter_keys(
    invoke_module: Any, tmp_path: Path
) -> None:
    base_env = {
        "WORKSPACE_ROOT": "/old/workspace",
        "STIGMERGY_EXEC_BACKEND": "local",
    }

    env = invoke_module.build_server_env(
        base_env,
        workspace=tmp_path / "workspace",
        artifacts_dir=tmp_path / "artifacts",
        container="c",
        workdir="/testbed",
        docker_timeout_s=30,
    )

    assert env["WORKSPACE_ROOT"] == str(tmp_path / "workspace")
    assert env["STIGMERGY_EXEC_BACKEND"] == "docker"
    assert env["STIGMERGY_DOCKER_TIMEOUT_S"] == "30"


# ---------------------------------------------------------- result payload


def test_parse_result_payload_prefers_structured_content(
    invoke_module: Any,
) -> None:
    structured = {"status": "completed", "passed": True}
    assert invoke_module.parse_result_payload(
        structured, json.dumps({"status": "wrong"})
    ) == structured


def test_parse_result_payload_parses_json_string_structured_content(
    invoke_module: Any,
) -> None:
    assert invoke_module.parse_result_payload('{"a": 1}', "") == {"a": 1}


def test_parse_result_payload_returns_non_json_structured_string_as_is(
    invoke_module: Any,
) -> None:
    assert invoke_module.parse_result_payload("plain text", "") == "plain text"


def test_parse_result_payload_falls_back_to_json_text(invoke_module: Any) -> None:
    assert invoke_module.parse_result_payload(None, '{"b": 2}') == {"b": 2}


def test_parse_result_payload_returns_none_for_non_json_or_blank_text(
    invoke_module: Any,
) -> None:
    assert invoke_module.parse_result_payload(None, "not json at all") is None
    assert invoke_module.parse_result_payload(None, "") is None
    assert invoke_module.parse_result_payload(None, "   \n") is None


# ------------------------------------------------------------- content text


def test_extract_content_text_joins_text_blocks(invoke_module: Any) -> None:
    blocks = [
        {"type": "text", "text": "first line"},
        {"type": "text", "text": "second line"},
    ]
    assert invoke_module.extract_content_text(blocks) == "first line\nsecond line"


def test_extract_content_text_ignores_non_text_blocks(invoke_module: Any) -> None:
    blocks = [
        {"type": "image", "data": "base64...", "text": "should be ignored"},
        {"type": "text", "text": "visible"},
        {"type": "resource", "uri": "file:///x"},
    ]
    assert invoke_module.extract_content_text(blocks) == "visible"


def test_extract_content_text_returns_empty_when_only_non_text_blocks(
    invoke_module: Any,
) -> None:
    blocks = [{"type": "image", "data": "base64..."}, {"type": "resource"}]
    assert invoke_module.extract_content_text(blocks) == ""
    assert invoke_module.extract_content_text([]) == ""


def test_extract_content_text_falls_back_to_text_fields_without_type(
    invoke_module: Any,
) -> None:
    blocks = [
        {"text": "untyped one"},
        {"text": "untyped two"},
        {"data": "no text field"},
        {"text": None},
    ]
    assert invoke_module.extract_content_text(blocks) == "untyped one\nuntyped two"


def test_extract_content_text_skips_empty_text_blocks(invoke_module: Any) -> None:
    blocks = [
        {"type": "text", "text": ""},
        {"type": "text", "text": "kept"},
        {"type": "text"},
    ]
    assert invoke_module.extract_content_text(blocks) == "kept"


def test_extract_content_text_ignores_non_string_text_in_text_blocks(
    invoke_module: Any,
) -> None:
    blocks = [
        {"type": "text", "text": 123},
        {"type": "text", "text": "kept"},
    ]
    assert invoke_module.extract_content_text(blocks) == "kept"


# ------------------------------------------------------------- resolve paths


def _make_args(
    *,
    workspace: Path,
    artifacts_dir: Path,
    goal_file: Path,
    repo_root: Path | None,
    workdir: str = "/testbed",
) -> argparse.Namespace:
    return argparse.Namespace(
        workspace=str(workspace),
        container="stigmergy-fb-abc123",
        workdir=workdir,
        docker_timeout_s=30,
        goal_file=str(goal_file),
        artifacts_dir=str(artifacts_dir),
        overall_timeout_s=300,
        repo_root=str(repo_root) if repo_root is not None else None,
    )


def _make_repo(tmp_path: Path, name: str = "repo") -> Path:
    repo = tmp_path / name
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "main.py").write_text("# server\n", encoding="utf-8")
    return repo


def test_resolve_paths_returns_resolved_paths_and_goal_text(
    invoke_module: Any, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    artifacts_dir = tmp_path / "artifacts"
    goal_file = tmp_path / "problem_statement.txt"
    goal_file.write_text("Fix the failing feature.\n", encoding="utf-8")
    repo_root = _make_repo(tmp_path)

    resolved_workspace, resolved_artifacts, resolved_repo, goal_text = (
        invoke_module._resolve_paths(
            _make_args(
                workspace=workspace,
                artifacts_dir=artifacts_dir,
                goal_file=goal_file,
                repo_root=repo_root,
            )
        )
    )

    assert resolved_workspace == workspace.resolve()
    assert resolved_artifacts == artifacts_dir.resolve()
    assert resolved_artifacts.is_dir()
    assert resolved_repo == repo_root.resolve()
    assert goal_text == "Fix the failing feature.\n"


def test_resolve_paths_defaults_repo_root_to_stigmergy_checkout(
    invoke_module: Any, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    goal_file = tmp_path / "goal.txt"
    goal_file.write_text("do it", encoding="utf-8")
    expected_root = Path(invoke_module.__file__).resolve().parents[2]

    _workspace, _artifacts, repo_root, _goal = invoke_module._resolve_paths(
        _make_args(
            workspace=workspace,
            artifacts_dir=tmp_path / "artifacts",
            goal_file=goal_file,
            repo_root=None,
        )
    )

    assert repo_root == expected_root
    assert (repo_root / "src" / "main.py").is_file()


def test_resolve_paths_rejects_missing_goal_file(
    invoke_module: Any, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    repo_root = _make_repo(tmp_path)

    with pytest.raises(invoke_module.InvokeError, match="goal file does not exist"):
        invoke_module._resolve_paths(
            _make_args(
                workspace=workspace,
                artifacts_dir=tmp_path / "artifacts",
                goal_file=tmp_path / "missing.txt",
                repo_root=repo_root,
            )
        )


def test_resolve_paths_rejects_empty_goal_file(
    invoke_module: Any, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    goal_file = tmp_path / "goal.txt"
    goal_file.write_text("   \n\t\n", encoding="utf-8")
    repo_root = _make_repo(tmp_path)

    with pytest.raises(invoke_module.InvokeError, match="goal file is empty"):
        invoke_module._resolve_paths(
            _make_args(
                workspace=workspace,
                artifacts_dir=tmp_path / "artifacts",
                goal_file=goal_file,
                repo_root=repo_root,
            )
        )


def test_resolve_paths_rejects_missing_workspace(
    invoke_module: Any, tmp_path: Path
) -> None:
    goal_file = tmp_path / "goal.txt"
    goal_file.write_text("do it", encoding="utf-8")
    repo_root = _make_repo(tmp_path)

    with pytest.raises(invoke_module.InvokeError, match="workspace directory does not exist"):
        invoke_module._resolve_paths(
            _make_args(
                workspace=tmp_path / "missing-workspace",
                artifacts_dir=tmp_path / "artifacts",
                goal_file=goal_file,
                repo_root=repo_root,
            )
        )


def test_resolve_paths_rejects_repo_root_without_server(
    invoke_module: Any, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    goal_file = tmp_path / "goal.txt"
    goal_file.write_text("do it", encoding="utf-8")
    bad_repo = tmp_path / "bad-repo"
    bad_repo.mkdir()

    with pytest.raises(invoke_module.InvokeError, match="MCP server not found"):
        invoke_module._resolve_paths(
            _make_args(
                workspace=workspace,
                artifacts_dir=tmp_path / "artifacts",
                goal_file=goal_file,
                repo_root=bad_repo,
            )
        )


@pytest.mark.parametrize("workdir", ["testbed", "./testbed", "/testbed/../etc", "/.."])
def test_resolve_paths_rejects_bad_workdir(
    invoke_module: Any, tmp_path: Path, workdir: str
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    goal_file = tmp_path / "goal.txt"
    goal_file.write_text("do it", encoding="utf-8")
    repo_root = _make_repo(tmp_path)

    with pytest.raises(invoke_module.InvokeError, match="invalid container workdir"):
        invoke_module._resolve_paths(
            _make_args(
                workspace=workspace,
                artifacts_dir=tmp_path / "artifacts",
                goal_file=goal_file,
                repo_root=repo_root,
                workdir=workdir,
            )
        )
