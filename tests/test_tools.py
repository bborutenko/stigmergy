"""The custom tools resolve their paths through the configured workspace."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tools import judger_run_query, run_query, search

_DUMMY_ENV = {
    "PLANNER_MODEL": "test/planner",
    "GENERAL_MODEL": "test/general",
    "BUILDER_MODEL": "test/builder",
    "JUDGER_MODEL": "test/judger",
    "API_PROVIDER": "openrouter",
    "API_KEY": "offline-test-key",
}


@pytest.fixture(autouse=True)
def _offline_settings(monkeypatch: pytest.MonkeyPatch):
    # Both tools resolve relative paths through ``workspace_root``, which imports
    # settings; complete dummy values keep that import off the real .env.
    for name, value in _DUMMY_ENV.items():
        monkeypatch.setenv(name, value)
    import config.settings as settings

    return settings


def _workspace(
    monkeypatch: pytest.MonkeyPatch, settings, tmp_path: Path
) -> Path:
    workspace = tmp_path / "project"
    workspace.mkdir()
    monkeypatch.setattr(settings.st, "WORKSPACE_ROOT", str(workspace))
    return workspace


def test_search_finds_a_keyword_inside_the_workspace_not_the_cwd(
    monkeypatch: pytest.MonkeyPatch, _offline_settings, tmp_path: Path
) -> None:
    workspace = _workspace(monkeypatch, _offline_settings, tmp_path)
    token = "zebra-quokka-7391"
    note = workspace / "note.md"
    note.write_text(f"# Notes\nThe {token} is only in the workspace.\n", encoding="utf-8")
    # Same keyword class, different token, outside the workspace: search must stay
    # rooted at the workspace even though the process cwd is the repository.
    (tmp_path / "outside.md").write_text("zebra-quokka-7391 outside\n", encoding="utf-8")

    result = search.invoke({"query": token})

    assert token in result
    assert str(note) in result
    assert str(tmp_path / "outside.md") not in result


def test_search_reports_a_missing_directory(
    monkeypatch: pytest.MonkeyPatch, _offline_settings, tmp_path: Path
) -> None:
    _workspace(monkeypatch, _offline_settings, tmp_path)

    assert search.invoke({"query": "x", "directory": "nope"}) == (
        "ERROR: directory not found: nope"
    )


def test_search_reports_no_matches(
    monkeypatch: pytest.MonkeyPatch, _offline_settings, tmp_path: Path
) -> None:
    workspace = _workspace(monkeypatch, _offline_settings, tmp_path)
    (workspace / "note.md").write_text("nothing relevant\n", encoding="utf-8")

    # ``directory`` defaults to "." and the message appends its own period, so the
    # rendered sentence ends in "..": assert the tool's real contract.
    assert search.invoke({"query": "absent"}) == (
        "No matches for 'absent' under .."
    )


def test_judger_run_query_description_points_at_the_project_store() -> None:
    assert judger_run_query.name == "run_query"
    description = judger_run_query.description
    assert ".stigmergy/stigmergy.db" in description
    assert "DB_PATH" in description


def test_run_query_description_does_not_advertise_the_project_store() -> None:
    description = run_query.description
    assert ".stigmergy/stigmergy.db" not in description


def _project_store(workspace: Path) -> Path:
    db = workspace / ".stigmergy" / "stigmergy.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE items (name TEXT)")
        conn.executemany("INSERT INTO items VALUES (?)", [("secret",)])
    return db


@pytest.mark.parametrize("use_absolute_path", [False, True])
def test_run_query_refuses_the_project_store_without_touching_it(
    monkeypatch: pytest.MonkeyPatch,
    _offline_settings,
    tmp_path: Path,
    use_absolute_path: bool,
) -> None:
    workspace = _workspace(monkeypatch, _offline_settings, tmp_path)
    monkeypatch.setattr(_offline_settings.st, "DB_PATH", ".stigmergy/stigmergy.db")
    db = _project_store(workspace)
    before_bytes = db.read_bytes()
    before_mtime = db.stat().st_mtime_ns

    db_path = str(db.resolve()) if use_absolute_path else ".stigmergy/stigmergy.db"
    result = run_query.invoke({"db_path": db_path, "sql": "SELECT name FROM items"})

    assert result == "ERROR: the stigmergy database is available only to the Judger."
    assert db.read_bytes() == before_bytes
    assert db.stat().st_mtime_ns == before_mtime


def test_judger_run_query_can_read_the_project_store(
    monkeypatch: pytest.MonkeyPatch, _offline_settings, tmp_path: Path
) -> None:
    workspace = _workspace(monkeypatch, _offline_settings, tmp_path)
    monkeypatch.setattr(_offline_settings.st, "DB_PATH", ".stigmergy/stigmergy.db")
    _project_store(workspace)

    result = judger_run_query.invoke(
        {
            "db_path": ".stigmergy/stigmergy.db",
            "sql": "SELECT name FROM items ORDER BY name",
        }
    )

    assert "name" in result
    assert "secret" in result


def test_run_query_reads_a_relative_database_inside_the_workspace(
    monkeypatch: pytest.MonkeyPatch, _offline_settings, tmp_path: Path
) -> None:
    workspace = _workspace(monkeypatch, _offline_settings, tmp_path)
    db = workspace / "data.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE items (name TEXT)")
        conn.executemany("INSERT INTO items VALUES (?)", [("alpha",), ("beta",)])

    result = run_query.invoke(
        {"db_path": "data.db", "sql": "SELECT name FROM items ORDER BY name"}
    )

    assert "name" in result
    assert "alpha" in result
    assert "beta" in result


def test_run_query_reports_a_missing_relative_database(
    monkeypatch: pytest.MonkeyPatch, _offline_settings, tmp_path: Path
) -> None:
    _workspace(monkeypatch, _offline_settings, tmp_path)

    assert run_query.invoke({"db_path": "absent.db", "sql": "SELECT 1"}) == (
        "ERROR: database file not found: absent.db"
    )
