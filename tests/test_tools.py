"""The custom tools resolve their paths through the configured workspace."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tools import run_query, search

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
