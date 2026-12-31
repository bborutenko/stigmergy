"""Pure-helper tests for the FeatureBench per-task adapter (run_task.py).

No test here needs Docker, FeatureBench or the dataset: only the module's
stdlib helpers are exercised, with FeatureBench's ``TaskInstance`` replaced by
a fake in ``sys.modules`` for the single test that imports it.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
import types
from pathlib import Path
from typing import Any

import pytest


# ------------------------------------------------------------------- workdir


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("/testbed", "/testbed"),
        ("/testbed/", "/testbed"),
        ("//testbed//sub/", "/testbed/sub"),
        ("/workspace/repo", "/workspace/repo"),
    ],
)
def test_normalize_workdir_accepts_and_normalizes_absolute_posix_paths(
    run_task_module: Any, raw: str, expected: str
) -> None:
    assert run_task_module.normalize_workdir(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "testbed",
        "./testbed",
        "/",
        "///",
        "/testbed\\sub",
        "\\testbed",
        "/testbed/../etc",
        "/../testbed",
    ],
)
def test_normalize_workdir_rejects_unsafe_paths(
    run_task_module: Any, raw: str
) -> None:
    with pytest.raises(run_task_module.BenchmarkError):
        run_task_module.normalize_workdir(raw)


def test_normalize_workdir_rejects_non_string(run_task_module: Any) -> None:
    with pytest.raises(run_task_module.BenchmarkError):
        run_task_module.normalize_workdir(None)  # type: ignore[arg-type]


# ---------------------------------------------------------------- run dirs


def test_prepare_run_directories_creates_layout(
    run_task_module: Any, tmp_path: Path
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    run_dir = tmp_path / "run"

    paths = run_task_module.prepare_run_directories(run_dir, repo_root)

    assert paths.run_dir == run_dir.resolve()
    assert paths.workspace == (run_dir / "workspace").resolve()
    assert paths.artifacts == (run_dir / "artifacts").resolve()
    assert paths.eval_dir == (run_dir / "eval").resolve()
    assert paths.workspace.is_dir()
    assert paths.artifacts.is_dir()
    assert paths.eval_dir.is_dir()


def test_prepare_run_directories_accepts_existing_empty_dir(
    run_task_module: Any, tmp_path: Path
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    paths = run_task_module.prepare_run_directories(run_dir, repo_root)

    assert paths.workspace.is_dir()


def test_prepare_run_directories_rejects_non_empty_run_dir(
    run_task_module: Any, tmp_path: Path
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "leftover.txt").write_text("old run", encoding="utf-8")

    with pytest.raises(run_task_module.BenchmarkError, match="non-empty"):
        run_task_module.prepare_run_directories(run_dir, repo_root)


def test_prepare_run_directories_rejects_run_dir_that_is_a_file(
    run_task_module: Any, tmp_path: Path
) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    run_dir = tmp_path / "run"
    run_dir.write_text("not a dir", encoding="utf-8")

    with pytest.raises(run_task_module.BenchmarkError, match="not a directory"):
        run_task_module.prepare_run_directories(run_dir, repo_root)


def test_prepare_run_directories_rejects_workspace_equal_to_repo_root(
    run_task_module: Any, tmp_path: Path
) -> None:
    run_dir = tmp_path / "run"
    workspace = run_dir / "workspace"

    with pytest.raises(run_task_module.BenchmarkError, match="repository root"):
        run_task_module.prepare_run_directories(run_dir, workspace)


# ---------------------------------------------------------------- task data


@pytest.mark.parametrize(
    ("instance_id", "expected"),
    [
        ("owner__repo-123.lv1", 1),
        ("owner__repo-123.lv2", 2),
        ("task.lv1", 1),
    ],
)
def test_parse_level_from_instance_id(
    run_task_module: Any, instance_id: str, expected: int
) -> None:
    assert run_task_module.parse_level_from_instance_id(instance_id) == expected


@pytest.mark.parametrize(
    "instance_id",
    ["", "owner__repo-123", "owner__repo-123.lv3", "owner__repo-123.lv1.extra"],
)
def test_parse_level_from_instance_id_rejects_unknown(
    run_task_module: Any, instance_id: str
) -> None:
    with pytest.raises(run_task_module.BenchmarkError):
        run_task_module.parse_level_from_instance_id(instance_id)


class _FakeInstance:
    def __init__(self, data: dict[str, Any], config: dict[str, Any]) -> None:
        self.data = data
        self._config = config
        self.instance_id = data.get("instance_id")
        self.problem_statement = "fix the bug"

    def get_docker_runtime_config(self) -> dict[str, Any]:
        return dict(self._config)


def _install_fake_task_instance(
    monkeypatch: pytest.MonkeyPatch,
    *,
    config: dict[str, Any] | None = None,
    from_dict_error: Exception | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    state: dict[str, Any] = {"config": config if config is not None else {"need_gpu": False}}

    class FakeTaskInstance:
        @classmethod
        def from_dict(cls, data: dict[str, Any]) -> _FakeInstance:
            calls.append(dict(data))
            if from_dict_error is not None:
                raise from_dict_error
            return _FakeInstance(dict(data), dict(state["config"]))

    for name in ("featurebench", "featurebench.infer", "featurebench.infer.models"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    models_mod = sys.modules["featurebench.infer.models"]
    models_mod.TaskInstance = FakeTaskInstance  # type: ignore[attr-defined]
    return calls, state


def test_build_task_instance_passes_parsed_level_to_task_instance(
    run_task_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls, _state = _install_fake_task_instance(monkeypatch)
    row = {"instance_id": "owner__repo-9.lv2", "problem_statement": "fix it"}

    instance, config = run_task_module.build_task_instance(row)

    assert len(calls) == 1
    assert calls[0]["instance_id"] == "owner__repo-9.lv2"
    assert calls[0]["level"] == 2
    assert instance.instance_id == "owner__repo-9.lv2"
    assert config == {"need_gpu": False}


def test_build_task_instance_refuses_gpu_tasks(
    run_task_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_task_instance(monkeypatch, config={"need_gpu": True})
    row = {"instance_id": "owner__repo-9.lv1"}

    with pytest.raises(run_task_module.BenchmarkError, match="GPU"):
        run_task_module.build_task_instance(row)


def test_build_task_instance_allows_gpu_tasks_when_opted_in(
    run_task_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls, _state = _install_fake_task_instance(monkeypatch, config={"need_gpu": True})
    row = {"instance_id": "owner__repo-9.lv1"}

    instance, config = run_task_module.build_task_instance(row, allow_gpu=True)

    assert len(calls) == 1
    assert calls[0]["instance_id"] == "owner__repo-9.lv1"
    assert instance.instance_id == "owner__repo-9.lv1"
    assert config == {"need_gpu": True}


def test_build_parser_allow_gpu_flag_defaults_false(
    run_task_module: Any,
) -> None:
    parser = run_task_module.build_parser()

    args = parser.parse_args(["--split", "lite", "--task-id", "owner__repo-1.lv1"])
    assert args.allow_gpu is False

    enabled = parser.parse_args(
        ["--split", "lite", "--task-id", "owner__repo-1.lv1", "--allow-gpu"]
    )
    assert enabled.allow_gpu is True


def test_main_passes_allow_gpu_from_cli_to_pipeline(
    run_task_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[Any] = []

    def fake_run_pipeline(args: Any) -> int:
        captured.append(args)
        return 0

    monkeypatch.setattr(run_task_module, "run_pipeline", fake_run_pipeline)

    assert run_task_module.main(
        ["--split", "lite", "--task-id", "owner__repo-1.lv1", "--allow-gpu"]
    ) == 0
    assert len(captured) == 1
    assert captured[0].allow_gpu is True


def test_build_task_instance_wraps_task_instance_validation_error(
    run_task_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_fake_task_instance(monkeypatch, from_dict_error=ValueError("bad row"))
    row = {"instance_id": "owner__repo-9.lv1"}

    with pytest.raises(run_task_module.BenchmarkError, match="bad row"):
        run_task_module.build_task_instance(row)


def test_build_task_instance_rejects_unparseable_instance_id(
    run_task_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls, _state = _install_fake_task_instance(monkeypatch)
    row = {"instance_id": "owner__repo-9.lv9"}

    with pytest.raises(run_task_module.BenchmarkError):
        run_task_module.build_task_instance(row)
    assert calls == []


# ------------------------------------------------------------- agent state


def test_move_stigmergy_state_copies_and_removes_when_present(
    run_task_module: Any, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    artifacts = tmp_path / "artifacts"
    state_dir = workspace / ".stigmergy"
    (state_dir / "logs").mkdir(parents=True)
    (state_dir / "run.json").write_text('{"ok": true}', encoding="utf-8")
    (state_dir / "logs" / "agent.log").write_text("hello", encoding="utf-8")
    artifacts.mkdir()

    had_state = run_task_module.move_stigmergy_state(workspace, artifacts)

    assert had_state is True
    destination = artifacts / "stigmergy-state"
    assert (destination / "run.json").read_text(encoding="utf-8") == '{"ok": true}'
    assert (destination / "logs" / "agent.log").read_text(encoding="utf-8") == "hello"
    assert not state_dir.exists()


def test_move_stigmergy_state_returns_false_when_absent(
    run_task_module: Any, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    artifacts = tmp_path / "artifacts"
    workspace.mkdir()
    artifacts.mkdir()

    had_state = run_task_module.move_stigmergy_state(workspace, artifacts)

    assert had_state is False
    assert not (artifacts / "stigmergy-state").exists()


def test_move_stigmergy_state_replaces_existing_destination(
    run_task_module: Any, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    artifacts = tmp_path / "artifacts"
    state_dir = workspace / ".stigmergy"
    state_dir.mkdir(parents=True)
    (state_dir / "new.txt").write_text("new", encoding="utf-8")
    old_destination = artifacts / "stigmergy-state"
    old_destination.mkdir(parents=True)
    (old_destination / "stale.txt").write_text("stale", encoding="utf-8")

    assert run_task_module.move_stigmergy_state(workspace, artifacts) is True

    assert (old_destination / "new.txt").read_text(encoding="utf-8") == "new"
    assert not (old_destination / "stale.txt").exists()


def test_patch_contains_stigmergy_state_detects_state_path(
    run_task_module: Any,
) -> None:
    patch = (
        "diff --git a/.stigmergy/agent.log b/.stigmergy/agent.log\n"
        "+++ b/.stigmergy/agent.log\n"
    )
    assert run_task_module.patch_contains_stigmergy_state(patch) is True


def test_patch_contains_stigmergy_state_false_for_clean_patch(
    run_task_module: Any,
) -> None:
    patch = "diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n"
    assert run_task_module.patch_contains_stigmergy_state(patch) is False
    assert run_task_module.patch_contains_stigmergy_state("") is False


# -------------------------------------------------------------- predictions


def test_build_prediction_record_success_preserves_patch(
    run_task_module: Any,
) -> None:
    record = run_task_module.build_prediction_record(
        instance_id="owner__repo-1.lv1",
        patch="diff --git a/a.py b/a.py\n",
        model_name="stigmergy-test",
        success=True,
    )

    assert record == {
        "instance_id": "owner__repo-1.lv1",
        "model_patch": "diff --git a/a.py b/a.py\n",
        "model_name_or_path": "stigmergy-test",
        "n_attempt": 1,
        "success": True,
    }


def test_build_prediction_record_none_patch_becomes_empty_string(
    run_task_module: Any,
) -> None:
    record = run_task_module.build_prediction_record(
        instance_id="owner__repo-1.lv1",
        patch=None,
        model_name="stigmergy-test",
        success=False,
    )

    assert record["model_patch"] == ""
    assert record["success"] is False


def test_build_prediction_record_failure_clears_patch(run_task_module: Any) -> None:
    record = run_task_module.build_prediction_record(
        instance_id="owner__repo-1.lv1",
        patch="diff --git a/a.py b/a.py\n",
        model_name="stigmergy-test",
        success=False,
    )

    assert record["success"] is False
    assert record["model_patch"] == ""


def test_write_predictions_writes_one_json_line_and_creates_parents(
    run_task_module: Any, tmp_path: Path
) -> None:
    path = tmp_path / "nested" / "eval" / "predictions.jsonl"
    record = run_task_module.build_prediction_record(
        instance_id="owner__repo-2.lv2",
        patch="diff\n",
        model_name="model-x",
        success=True,
    )

    returned = run_task_module.write_predictions(path, record)

    assert returned == path
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    parsed = json.loads(lines[0])
    assert parsed["instance_id"] == "owner__repo-2.lv2"
    assert parsed["model_patch"] == "diff\n"
    assert parsed["model_name_or_path"] == "model-x"
    assert parsed["n_attempt"] == 1
    assert parsed["success"] is True


# -------------------------------------------------------------------- eval


def _write_report(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_parse_eval_report_extracts_per_instance_fields(
    run_task_module: Any, tmp_path: Path
) -> None:
    report = _write_report(
        tmp_path / "report.json",
        {
            "owner__repo-1.lv1": {
                "resolved": True,
                "pass_rate": 0.75,
                "tests_status": {
                    "FAIL_TO_PASS": {"success": ["t1", "t2"], "failure": ["t3"]},
                    "PASS_TO_PASS": {"success": ["t4"], "failure": ["t5", "t6"]},
                },
                "patch_successfully_applied": True,
                "patch_exists": True,
                "error": None,
            }
        },
    )

    parsed = run_task_module.parse_eval_report(report, "owner__repo-1.lv1")

    assert parsed["report_path"] == str(report)
    assert parsed["resolved"] is True
    assert parsed["pass_rate"] == 0.75
    assert parsed["f2p_success"] == 2
    assert parsed["f2p_failure"] == 1
    assert parsed["p2p_success"] == 1
    assert parsed["p2p_failure"] == 2
    assert parsed["patch_successfully_applied"] is True
    assert parsed["patch_exists"] is True
    assert parsed["error"] is None


def test_parse_eval_report_extracts_failure_flags_and_error(
    run_task_module: Any, tmp_path: Path
) -> None:
    report = _write_report(
        tmp_path / "report.json",
        {
            "inst.lv1": {
                "resolved": False,
                "pass_rate": 0.0,
                "tests_status": {
                    "FAIL_TO_PASS": {"success": [], "failure": ["t1"]},
                    "PASS_TO_PASS": {"success": [], "failure": []},
                },
                "patch_successfully_applied": False,
                "patch_exists": False,
                "error": "patch did not apply",
            }
        },
    )

    parsed = run_task_module.parse_eval_report(report, "inst.lv1")

    assert parsed["resolved"] is False
    assert parsed["pass_rate"] == 0.0
    assert parsed["f2p_success"] == 0
    assert parsed["f2p_failure"] == 1
    assert parsed["p2p_success"] == 0
    assert parsed["p2p_failure"] == 0
    assert parsed["patch_successfully_applied"] is False
    assert parsed["patch_exists"] is False
    assert parsed["error"] == "patch did not apply"


def test_parse_eval_report_reports_missing_instance_entry(
    run_task_module: Any, tmp_path: Path
) -> None:
    report = _write_report(tmp_path / "report.json", {"other-instance": {"resolved": True}})

    parsed = run_task_module.parse_eval_report(report, "inst.lv1")

    assert parsed["resolved"] is None
    assert parsed["error"] is not None
    assert "missing entry" in parsed["error"]
    assert "inst.lv1" in parsed["error"]


def test_parse_eval_report_falls_back_to_summary_attempt(
    run_task_module: Any, tmp_path: Path
) -> None:
    report = _write_report(
        tmp_path / "report.json",
        {"attempt_1": {"resolved_instances": 2, "pass_rate": 0.5}},
    )

    parsed = run_task_module.parse_eval_report(report, "inst.lv1")

    assert parsed["resolved"] is True
    assert parsed["pass_rate"] == 0.5
    assert parsed["error"] is not None


def test_parse_eval_report_handles_unreadable_and_non_object_reports(
    run_task_module: Any, tmp_path: Path
) -> None:
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    parsed_bad = run_task_module.parse_eval_report(bad_json, "inst.lv1")
    assert parsed_bad["error"] is not None
    assert "unreadable" in parsed_bad["error"]

    list_report = _write_report(tmp_path / "list.json", [1, 2])
    parsed_list = run_task_module.parse_eval_report(list_report, "inst.lv1")
    assert parsed_list["error"] == "eval report is not a JSON object"

    missing = tmp_path / "does-not-exist.json"
    parsed_missing = run_task_module.parse_eval_report(missing, "inst.lv1")
    assert parsed_missing["error"] is not None
    assert "unreadable" in parsed_missing["error"]


def test_parse_eval_report_extracts_failing_test_names_and_counts(
    run_task_module: Any, tmp_path: Path
) -> None:
    report = _write_report(
        tmp_path / "report.json",
        {
            "inst.lv1": {
                "resolved": False,
                "pass_rate": 0.25,
                "tests_status": {
                    "FAIL_TO_PASS": {"success": ["t1"], "failure": ["t2", "t3"]},
                    "PASS_TO_PASS": {"success": ["t4"], "failure": ["t5", "t6", "t7"]},
                },
                "patch_successfully_applied": True,
                "patch_exists": True,
                "error": None,
            }
        },
    )

    parsed = run_task_module.parse_eval_report(report, "inst.lv1")

    assert parsed["failing_tests"] == {
        "FAIL_TO_PASS": ["t2", "t3"],
        "PASS_TO_PASS": ["t5", "t6", "t7"],
    }
    assert parsed["f2p_failure"] == 2
    assert parsed["p2p_failure"] == 3


def test_parse_eval_report_test_output_path_present_when_sibling_exists(
    run_task_module: Any, tmp_path: Path
) -> None:
    report = _write_report(
        tmp_path / "report.json",
        {
            "inst.lv1": {
                "resolved": True,
                "tests_status": {
                    "FAIL_TO_PASS": {"success": [], "failure": []},
                    "PASS_TO_PASS": {"success": [], "failure": []},
                },
            }
        },
    )
    output = tmp_path / "test_output.txt"
    output.write_text("pytest output", encoding="utf-8")

    parsed = run_task_module.parse_eval_report(report, "inst.lv1")

    assert parsed["test_output_path"] == str(output)


def test_parse_eval_report_test_output_path_none_when_sibling_absent(
    run_task_module: Any, tmp_path: Path
) -> None:
    report = _write_report(
        tmp_path / "report.json",
        {
            "inst.lv1": {
                "resolved": True,
                "tests_status": {
                    "FAIL_TO_PASS": {"success": [], "failure": []},
                    "PASS_TO_PASS": {"success": [], "failure": []},
                },
            }
        },
    )

    parsed = run_task_module.parse_eval_report(report, "inst.lv1")

    assert parsed["test_output_path"] is None


def test_parse_eval_report_failing_tests_default_empty_on_fallbacks(
    run_task_module: Any, tmp_path: Path
) -> None:
    expected_empty = {"FAIL_TO_PASS": [], "PASS_TO_PASS": []}

    # Missing instance entry with summary fallback.
    summary = _write_report(
        tmp_path / "summary.json",
        {"attempt_1": {"resolved_instances": 1, "pass_rate": 1.0}},
    )
    parsed_summary = run_task_module.parse_eval_report(summary, "inst.lv1")
    assert parsed_summary["failing_tests"] == expected_empty

    # Missing entry with no summary.
    missing_entry = _write_report(tmp_path / "other.json", {"other": {"resolved": True}})
    parsed_missing = run_task_module.parse_eval_report(missing_entry, "inst.lv1")
    assert parsed_missing["failing_tests"] == expected_empty

    # Unreadable report.
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    parsed_bad = run_task_module.parse_eval_report(bad, "inst.lv1")
    assert parsed_bad["failing_tests"] == expected_empty

    # Entry with no tests_status.
    no_status = _write_report(tmp_path / "nostatus.json", {"inst.lv1": {"resolved": True}})
    parsed_no_status = run_task_module.parse_eval_report(no_status, "inst.lv1")
    assert parsed_no_status["failing_tests"] == expected_empty
    assert parsed_no_status["f2p_failure"] == 0
    assert parsed_no_status["p2p_failure"] == 0


def test_copy_eval_reflection_copies_report_and_test_output(
    run_task_module: Any, tmp_path: Path
) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    report = _write_report(tmp_path / "eval" / "report.json", {"inst.lv1": {"resolved": True}})
    test_output = report.with_name("test_output.txt")
    test_output.write_text("pytest log", encoding="utf-8")

    result = run_task_module.copy_eval_reflection(
        run_dir, report, {"test_output_path": str(test_output)}
    )

    reflection_dir = run_dir / "reflection"
    assert result["dir"] == str(reflection_dir)
    assert result["report_path"] == str(reflection_dir / "report.json")
    assert result["test_output_path"] == str(reflection_dir / "test_output.txt")
    assert (reflection_dir / "report.json").read_text(encoding="utf-8") == report.read_text(
        encoding="utf-8"
    )
    assert (reflection_dir / "test_output.txt").read_text(encoding="utf-8") == "pytest log"


def test_copy_eval_reflection_copies_report_when_test_output_missing(
    run_task_module: Any, tmp_path: Path
) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    report = _write_report(tmp_path / "eval" / "report.json", {"inst.lv1": {"resolved": False}})

    # Key absent entirely.
    result_absent = run_task_module.copy_eval_reflection(run_dir, report, {})
    assert result_absent["report_path"] == str(run_dir / "reflection" / "report.json")
    assert result_absent["test_output_path"] is None
    assert (run_dir / "reflection" / "report.json").is_file()
    assert not (run_dir / "reflection" / "test_output.txt").exists()

    # Key present but points at a nonexistent file.
    result_missing = run_task_module.copy_eval_reflection(
        run_dir, report, {"test_output_path": str(tmp_path / "nope.txt")}
    )
    assert result_missing["test_output_path"] is None
    assert not (run_dir / "reflection" / "test_output.txt").exists()

    # Key present but not a string.
    result_non_string = run_task_module.copy_eval_reflection(
        run_dir, report, {"test_output_path": None}
    )
    assert result_non_string["test_output_path"] is None


def test_empty_eval_diag_includes_new_defaults(run_task_module: Any) -> None:
    diag = run_task_module._empty_eval_diag(skipped=True, reason="--skip-eval")

    assert diag["test_output_path"] is None
    assert diag["failing_tests"] == {"FAIL_TO_PASS": [], "PASS_TO_PASS": []}


def test_print_summary_prints_reflection_line_when_present(
    run_task_module: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    run_task_module._print_summary(
        {
            "instance_id": "inst.lv1",
            "success": True,
            "stigmergy_invoke": {"exit_code": 0},
            "patch": {"bytes": 10},
            "eval": {"resolved": True, "pass_rate": 1.0},
            "reflection": {"dir": "/tmp/run/reflection"},
            "run_dir": "/tmp/run",
        }
    )

    out = capsys.readouterr().out
    assert "reflection: /tmp/run/reflection" in out


def test_print_summary_omits_reflection_line_when_absent(
    run_task_module: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    run_task_module._print_summary(
        {
            "instance_id": "inst.lv1",
            "success": False,
            "stigmergy_invoke": {},
            "patch": {},
            "eval": {},
            "reflection": None,
            "run_dir": "/tmp/run",
        }
    )

    out = capsys.readouterr().out
    assert "reflection:" not in out


def test_select_eval_report_prefers_instance_attempt_one_report(
    run_task_module: Any, tmp_path: Path
) -> None:
    eval_dir = tmp_path / "eval"
    preferred = _write_report(
        eval_dir / "eval_outputs" / "inst.lv1" / "attempt-1" / "report.json",
        {"inst.lv1": {"resolved": True}},
    )
    other = _write_report(
        eval_dir / "eval_outputs" / "inst.lv1" / "attempt-2" / "report.json",
        {"inst.lv1": {"resolved": False}},
    )
    # Make the non-preferred report strictly newer.
    os.utime(preferred, (1_000_000, 1_000_000))
    os.utime(other, (2_000_000, 2_000_000))

    selected = run_task_module.select_eval_report(eval_dir, "inst.lv1")

    assert selected == preferred


def test_select_eval_report_prefers_newest_attempt_one_when_several(
    run_task_module: Any, tmp_path: Path
) -> None:
    eval_dir = tmp_path / "eval"
    older = _write_report(
        eval_dir / "eval_outputs" / "inst.lv1" / "attempt-1" / "report.json",
        {"inst.lv1": {"resolved": False}},
    )
    newer_root = eval_dir / "other" / "eval_outputs" / "inst.lv1" / "attempt-1"
    newer = _write_report(newer_root / "report.json", {"inst.lv1": {"resolved": True}})
    os.utime(older, (1_000_000, 1_000_000))
    os.utime(newer, (2_000_000, 2_000_000))

    assert run_task_module.select_eval_report(eval_dir, "inst.lv1") == newer

    os.utime(older, (3_000_000, 3_000_000))
    assert run_task_module.select_eval_report(eval_dir, "inst.lv1") == older


def test_select_eval_report_falls_back_to_newest_report(
    run_task_module: Any, tmp_path: Path
) -> None:
    eval_dir = tmp_path / "eval"
    older = _write_report(eval_dir / "run-a" / "report.json", {})
    newer = _write_report(eval_dir / "run-b" / "report.json", {})
    os.utime(older, (1_000_000, 1_000_000))
    os.utime(newer, (2_000_000, 2_000_000))

    assert run_task_module.select_eval_report(eval_dir, "inst.lv1") == newer


def test_select_eval_report_returns_none_when_no_report(
    run_task_module: Any, tmp_path: Path
) -> None:
    assert run_task_module.select_eval_report(tmp_path / "missing", "inst.lv1") is None
    empty = tmp_path / "empty"
    empty.mkdir()
    assert run_task_module.select_eval_report(empty, "inst.lv1") is None


# --------------------------------------------------------------- summaries


def test_summarize_mcp_result_extracts_success_fields(run_task_module: Any) -> None:
    summary = run_task_module.summarize_mcp_result(
        {
            "ok": True,
            "is_error": False,
            "error": None,
            "result": {
                "run_id": "run-7",
                "attempt": 2,
                "status": "completed",
                "passed": True,
                "summary": "all done",
                "error": "",
            },
        }
    )

    assert summary == {
        "ok": True,
        "is_error": False,
        "error": "",
        "run_id": "run-7",
        "attempt": 2,
        "status": "completed",
        "passed": True,
        "summary": "all done",
        "result_error": "",
        "result_present": True,
    }


def test_summarize_mcp_result_reports_error_and_missing_result(
    run_task_module: Any,
) -> None:
    summary = run_task_module.summarize_mcp_result(
        {"ok": False, "error": "boom", "result": None}
    )

    assert summary["ok"] is False
    assert summary["is_error"] is False
    assert summary["error"] == "boom"
    assert summary["result_present"] is False
    assert summary["status"] is None
    assert summary["passed"] is None
    assert summary["result_error"] == ""


def test_summarize_mcp_result_coerces_non_string_error(
    run_task_module: Any,
) -> None:
    summary = run_task_module.summarize_mcp_result(
        {"ok": False, "error": 42, "is_error": True, "result": "not-a-dict"}
    )

    assert summary["error"] == "42"
    assert summary["is_error"] is True
    assert summary["result_present"] is False


def test_summarize_plan_extracts_fields(run_task_module: Any) -> None:
    plan = {
        "description": "Do the thing",
        "tasks": [{"id": "1"}, {"id": "2"}],
        "sequence": ["1", "2"],
        "extra": "ignored",
    }

    assert run_task_module.summarize_plan(plan) == {
        "description": "Do the thing",
        "tasks": [{"id": "1"}, {"id": "2"}],
        "sequence": ["1", "2"],
    }


def test_summarize_plan_coerces_invalid_collections_and_rejects_non_dict(
    run_task_module: Any,
) -> None:
    assert run_task_module.summarize_plan(
        {"description": None, "tasks": "oops", "sequence": {"a": 1}}
    ) == {"description": None, "tasks": [], "sequence": []}
    assert run_task_module.summarize_plan(None) is None
    assert run_task_module.summarize_plan([1, 2]) is None


# --------------------------------------------------------- invoke command


def test_build_invoke_command_assembles_expected_arguments(
    run_task_module: Any, tmp_path: Path
) -> None:
    repo_root = run_task_module.REPO_ROOT
    workspace = tmp_path / "workspace"
    goal_file = tmp_path / "artifacts" / "problem_statement.txt"
    artifacts_dir = tmp_path / "artifacts"

    command = run_task_module.build_invoke_command(
        repo_root=repo_root,
        workspace=workspace,
        container_name="stigmergy-fb-abc123",
        workdir="/testbed",
        docker_timeout_s=45,
        goal_file=goal_file,
        artifacts_dir=artifacts_dir,
        overall_timeout_s=600,
    )

    assert all(isinstance(part, str) for part in command)
    script = str(repo_root / "benchmarks" / "featurebench" / "stigmergy_mcp_invoke.py")
    assert script in command

    def value_after(flag: str) -> str:
        index = command.index(flag)
        return command[index + 1]

    assert value_after("--workspace") == str(workspace)
    assert value_after("--container") == "stigmergy-fb-abc123"
    assert value_after("--workdir") == "/testbed"
    assert value_after("--docker-timeout-s") == "45"
    assert value_after("--goal-file") == str(goal_file)
    assert value_after("--artifacts-dir") == str(artifacts_dir)
    assert value_after("--overall-timeout-s") == "600"
    # The command carries only the goal-file path, never the statement text.
    assert not any("PROBLEM_STATEMENT_TEXT" in part for part in command)


def test_build_invoke_command_rejects_missing_script(
    run_task_module: Any, tmp_path: Path
) -> None:
    repo_root = tmp_path / "empty-repo"
    repo_root.mkdir()

    with pytest.raises(run_task_module.BenchmarkError, match="invoke script not found"):
        run_task_module.build_invoke_command(
            repo_root=repo_root,
            workspace=tmp_path / "workspace",
            container_name="c",
            workdir="/testbed",
            docker_timeout_s=10,
            goal_file=tmp_path / "goal.txt",
            artifacts_dir=tmp_path / "artifacts",
            overall_timeout_s=100,
        )


def test_build_invoke_command_falls_back_to_repo_venv_python(
    run_task_module: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_root = tmp_path / "repo"
    script = repo_root / "benchmarks" / "featurebench" / "stigmergy_mcp_invoke.py"
    script.parent.mkdir(parents=True)
    script.write_text("# placeholder\n", encoding="utf-8")
    venv_python = repo_root / ".venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(run_task_module.shutil, "which", lambda _name: None)

    command = run_task_module.build_invoke_command(
        repo_root=repo_root,
        workspace=tmp_path / "workspace",
        container_name="c",
        workdir="/testbed",
        docker_timeout_s=10,
        goal_file=tmp_path / "goal.txt",
        artifacts_dir=tmp_path / "artifacts",
        overall_timeout_s=100,
    )

    assert command[:2] == [str(venv_python), str(script)]


def test_build_invoke_command_rejects_missing_runner(
    run_task_module: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_root = tmp_path / "repo"
    script = repo_root / "benchmarks" / "featurebench" / "stigmergy_mcp_invoke.py"
    script.parent.mkdir(parents=True)
    script.write_text("# placeholder\n", encoding="utf-8")
    monkeypatch.setattr(run_task_module.shutil, "which", lambda _name: None)

    with pytest.raises(run_task_module.BenchmarkError, match="neither 'uv'"):
        run_task_module.build_invoke_command(
            repo_root=repo_root,
            workspace=tmp_path / "workspace",
            container_name="c",
            workdir="/testbed",
            docker_timeout_s=10,
            goal_file=tmp_path / "goal.txt",
            artifacts_dir=tmp_path / "artifacts",
            overall_timeout_s=100,
        )


# ---------------------------------------------------------- run invocation


def test_run_stigmergy_invoke_records_success_and_captures_log(
    run_task_module: Any, tmp_path: Path
) -> None:
    log_path = tmp_path / "agent.log"
    command = [
        sys.executable,
        "-c",
        "import sys; print('stdout-line'); print('stderr-line', file=sys.stderr)",
    ]

    result = run_task_module.run_stigmergy_invoke(
        command, repo_root=tmp_path, log_path=log_path, timeout_s=30
    )

    assert result["exit_code"] == 0
    assert result["timed_out"] is False
    assert result["duration_s"] >= 0
    log_text = log_path.read_text(encoding="utf-8")
    assert "stdout-line" in log_text
    assert "stderr-line" in log_text


def test_run_stigmergy_invoke_records_nonzero_exit_code(
    run_task_module: Any, tmp_path: Path
) -> None:
    log_path = tmp_path / "agent.log"
    command = [sys.executable, "-c", "import sys; print('failing'); sys.exit(7)"]

    result = run_task_module.run_stigmergy_invoke(
        command, repo_root=tmp_path, log_path=log_path, timeout_s=30
    )

    assert result["exit_code"] == 7
    assert result["timed_out"] is False
    assert "failing" in log_path.read_text(encoding="utf-8")


def _pid_is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    completed = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=False,
    )
    stat = completed.stdout.strip()
    if not stat:
        return False
    return not stat.startswith("Z")


def test_run_stigmergy_invoke_times_out_and_kills_process_group(
    run_task_module: Any, tmp_path: Path
) -> None:
    log_path = tmp_path / "agent.log"
    pid_file = tmp_path / "pids.json"
    code = f"""
import json, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
with open({str(pid_file)!r}, "w", encoding="utf-8") as fh:
    json.dump({{"parent": __import__("os").getpid(), "child": child.pid}}, fh)
time.sleep(60)
"""
    command = [sys.executable, "-c", code]

    result = run_task_module.run_stigmergy_invoke(
        command, repo_root=tmp_path, log_path=log_path, timeout_s=1
    )

    assert result["timed_out"] is True
    assert result["exit_code"] is not None
    assert result["exit_code"] != 0
    assert result["duration_s"] < 20

    pids = json.loads(pid_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and (
        _pid_is_alive(pids["parent"]) or _pid_is_alive(pids["child"])
    ):
        time.sleep(0.1)
    assert not _pid_is_alive(pids["parent"]), "timed-out parent process survived"
    assert not _pid_is_alive(pids["child"]), "child in process group survived"


# ------------------------------------------------------------ docker helpers


class _FakeExecResult:
    def __init__(self, exit_code: int, output: Any = b"") -> None:
        self.exit_code = exit_code
        self.output = output


class _FakeContainer:
    def __init__(
        self,
        result: _FakeExecResult | None = None,
        error: Exception | None = None,
    ) -> None:
        self.calls: list[list[str]] = []
        self._result = result
        self._error = error

    def exec_run(self, command: list[str]) -> _FakeExecResult:
        self.calls.append(command)
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result


def test_configure_git_safe_directory_marks_workdir_as_safe(
    run_task_module: Any,
) -> None:
    container = _FakeContainer(_FakeExecResult(0, b""))

    run_task_module.configure_git_safe_directory(container, "/testbed")

    assert container.calls == [
        ["git", "config", "--global", "--add", "safe.directory", "/testbed"]
    ]


@pytest.mark.parametrize(
    ("output", "expected_fragment"),
    [
        (b"fatal: could not lock config file\n", "fatal: could not lock config file"),
        ("fatal: str output\n", "fatal: str output"),
        (None, ""),
    ],
)
def test_configure_git_safe_directory_raises_with_output_on_failure(
    run_task_module: Any,
    output: Any,
    expected_fragment: str,
) -> None:
    container = _FakeContainer(_FakeExecResult(128, output))

    with pytest.raises(run_task_module.BenchmarkError) as excinfo:
        run_task_module.configure_git_safe_directory(container, "/testbed")

    message = str(excinfo.value)
    assert "/testbed" in message
    assert expected_fragment in message


@pytest.mark.parametrize(
    ("mirror", "expected_url"),
    [
        ("http://archive.ubuntu.com/ubuntu", "http://archive.ubuntu.com/ubuntu"),
        ("http://archive.ubuntu.com/ubuntu/", "http://archive.ubuntu.com/ubuntu"),
        ("https://mirror.example.org/ubuntu///", "https://mirror.example.org/ubuntu"),
    ],
)
def test_configure_apt_mirror_rewrites_sources_with_normalized_mirror(
    run_task_module: Any, mirror: str, expected_url: str
) -> None:
    container = _FakeContainer(_FakeExecResult(0, b""))

    run_task_module.configure_apt_mirror(container, mirror)

    assert container.calls == [
        [
            "sed",
            "-i",
            f"s|http://mirrors.aliyun.com/ubuntu|{expected_url}|g",
            "/etc/apt/sources.list",
        ]
    ]


@pytest.mark.parametrize(
    "mirror",
    [
        "",
        "archive.ubuntu.com/ubuntu",
        "ftp://archive.ubuntu.com/ubuntu",
        " //archive.ubuntu.com/ubuntu",
    ],
)
def test_configure_apt_mirror_rejects_non_http_scheme(
    run_task_module: Any, mirror: str
) -> None:
    container = _FakeContainer(_FakeExecResult(0, b""))

    with pytest.raises(run_task_module.BenchmarkError, match="http"):
        run_task_module.configure_apt_mirror(container, mirror)

    assert container.calls == []


@pytest.mark.parametrize(
    "mirror",
    [
        "http://mirror|evil/ubuntu",
        "http://mirror evil/ubuntu",
        "http://mirror\tevil/ubuntu",
        "http://mirror\nevil/ubuntu",
    ],
)
def test_configure_apt_mirror_rejects_unsupported_characters(
    run_task_module: Any, mirror: str
) -> None:
    container = _FakeContainer(_FakeExecResult(0, b""))

    with pytest.raises(run_task_module.BenchmarkError, match="unsupported characters"):
        run_task_module.configure_apt_mirror(container, mirror)

    assert container.calls == []


@pytest.mark.parametrize(
    ("output", "expected_fragment"),
    [
        (b"sed: can't read /etc/apt/sources.list\n", "sed: can't read /etc/apt/sources.list"),
        ("sed: permission denied\n", "sed: permission denied"),
        (None, ""),
    ],
)
def test_configure_apt_mirror_raises_with_decoded_output_on_failure(
    run_task_module: Any,
    output: Any,
    expected_fragment: str,
) -> None:
    container = _FakeContainer(_FakeExecResult(1, output))

    with pytest.raises(run_task_module.BenchmarkError) as excinfo:
        run_task_module.configure_apt_mirror(container, "http://archive.ubuntu.com/ubuntu/")

    message = str(excinfo.value)
    assert "http://archive.ubuntu.com/ubuntu" in message
    assert expected_fragment in message


def test_restore_workspace_ownership_chowns_to_host_uid_and_gid(
    run_task_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "getuid", lambda: 1000)
    monkeypatch.setattr(os, "getgid", lambda: 2000)
    container = _FakeContainer(_FakeExecResult(0, b""))

    restored = run_task_module.restore_workspace_ownership(container, "/testbed")

    assert restored is True
    assert container.calls == [["chown", "-R", "1000:2000", "/testbed"]]


def test_restore_workspace_ownership_returns_false_and_warns_on_nonzero_exit(
    run_task_module: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(os, "getuid", lambda: 1000)
    monkeypatch.setattr(os, "getgid", lambda: 2000)
    container = _FakeContainer(
        _FakeExecResult(1, b"chown: changing ownership: Operation not permitted\n")
    )

    with caplog.at_level(logging.WARNING):
        restored = run_task_module.restore_workspace_ownership(container, "/testbed")

    assert restored is False
    assert "1000:2000" in caplog.text
    assert "chown: changing ownership: Operation not permitted" in caplog.text


def test_restore_workspace_ownership_returns_false_and_warns_when_exec_raises(
    run_task_module: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(os, "getuid", lambda: 1000)
    monkeypatch.setattr(os, "getgid", lambda: 2000)
    container = _FakeContainer(error=RuntimeError("container is gone"))

    with caplog.at_level(logging.WARNING):
        restored = run_task_module.restore_workspace_ownership(container, "/testbed")

    assert restored is False
    assert "container is gone" in caplog.text


def test_restore_workspace_ownership_returns_false_without_posix_ids(
    run_task_module: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(os, "getuid")
    monkeypatch.delattr(os, "getgid")
    container = _FakeContainer(_FakeExecResult(0, b""))

    restored = run_task_module.restore_workspace_ownership(container, "/testbed")

    assert restored is False
    assert container.calls == []
