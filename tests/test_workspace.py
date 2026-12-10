"""One working root: the env-driven setting every path and backend hangs off."""

from __future__ import annotations

from pathlib import Path

import pytest
from deepagents.backends.local_shell import LocalShellBackend

from workspace import (
    artifacts_root,
    resolve_in_workspace,
    workspace_backend,
    workspace_root,
)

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
    # ``workspace_root`` imports settings lazily on its first call; give the
    # module complete dummy values so that import never depends on a real .env.
    for name, value in _DUMMY_ENV.items():
        monkeypatch.setenv(name, value)
    import config.settings as settings

    return settings


def _set_root(
    monkeypatch: pytest.MonkeyPatch, settings, path: str | Path
) -> Path:
    """Point the settings singleton at ``path`` and return its resolved form."""
    monkeypatch.setattr(settings.st, "WORKSPACE_ROOT", str(path))
    return Path(path).expanduser().resolve()


def test_workspace_root_resolves_the_configured_folder(
    monkeypatch: pytest.MonkeyPatch, _offline_settings, tmp_path: Path
) -> None:
    workspace = tmp_path / "project"
    workspace.mkdir()
    resolved = _set_root(monkeypatch, _offline_settings, workspace)

    assert workspace_root() == resolved
    assert workspace_root().is_absolute()


def test_workspace_root_defaults_to_the_process_cwd(
    monkeypatch: pytest.MonkeyPatch, _offline_settings
) -> None:
    _set_root(monkeypatch, _offline_settings, ".")

    assert workspace_root() == Path.cwd().resolve()


def test_resolve_in_workspace_resolves_a_relative_path_under_the_root(
    monkeypatch: pytest.MonkeyPatch, _offline_settings, tmp_path: Path
) -> None:
    workspace = tmp_path / "project"
    resolved = _set_root(monkeypatch, _offline_settings, workspace)

    assert resolve_in_workspace("docs/report.md") == resolved / "docs" / "report.md"


def test_resolve_in_workspace_returns_an_absolute_path_as_it_is(
    monkeypatch: pytest.MonkeyPatch, _offline_settings, tmp_path: Path
) -> None:
    workspace = tmp_path / "project"
    _set_root(monkeypatch, _offline_settings, workspace)
    outside = tmp_path / "elsewhere" / "data.db"

    # An absolute path names a place on purpose; the workspace does not annex it.
    assert resolve_in_workspace(str(outside)) == outside.resolve()


def test_resolve_in_workspace_maps_dot_to_the_workspace_root(
    monkeypatch: pytest.MonkeyPatch, _offline_settings, tmp_path: Path
) -> None:
    workspace = tmp_path / "project"
    resolved = _set_root(monkeypatch, _offline_settings, workspace)

    assert resolve_in_workspace(".") == resolved


def test_workspace_backend_reads_and_lists_a_real_file(
    monkeypatch: pytest.MonkeyPatch, _offline_settings, tmp_path: Path
) -> None:
    workspace = tmp_path / "project"
    workspace.mkdir()
    (workspace / "note.txt").write_text("alpha\nbeta\n", encoding="utf-8")
    _set_root(monkeypatch, _offline_settings, workspace)

    backend = workspace_backend()

    assert isinstance(backend, LocalShellBackend)
    read = backend.read("note.txt")
    assert read.error is None
    assert read.file_data["content"] == "alpha\nbeta\n"

    listing = backend.ls(".")
    assert listing.error is None
    assert [entry["path"] for entry in listing.entries] == ["/note.txt"]


def test_artifacts_root_sits_hidden_inside_the_workspace(
    monkeypatch: pytest.MonkeyPatch, _offline_settings, tmp_path: Path
) -> None:
    workspace = tmp_path / "project"
    resolved = _set_root(monkeypatch, _offline_settings, workspace)

    assert artifacts_root() == resolved / ".stigmergy" / "runs"
