"""One working root: the env-driven setting every path and backend hangs off."""

from __future__ import annotations

from pathlib import Path

import pytest
from deepagents.backends.local_shell import LocalShellBackend

import workspace
import workspace.formatting
from workspace import (
    MAX_CHANGES_LIMIT,
    MAX_DIFF_CHARS,
    MAX_DIFF_INPUT_CHARS,
    build_change_record,
    db_path,
    extract_changes,
    format_changes,
    resolve_in_workspace,
    stat_fingerprint,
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


def _set_db(
    monkeypatch: pytest.MonkeyPatch, settings, value: str | Path
) -> None:
    monkeypatch.setattr(settings.st, "DB_PATH", str(value))


def test_workspace_backend_local_settings_return_local_shell(
    monkeypatch: pytest.MonkeyPatch, _offline_settings, tmp_path: Path
) -> None:
    workspace = tmp_path / "project"
    workspace.mkdir()
    resolved = _set_root(monkeypatch, _offline_settings, workspace)
    monkeypatch.setattr(_offline_settings.st, "EXEC_BACKEND", "local")
    monkeypatch.setenv("STIGMERGY_FACTORY_TEST_SECRET", "leaked")

    backend = workspace_backend()

    assert isinstance(backend, LocalShellBackend)
    assert backend.cwd == resolved
    assert backend.virtual_mode is True
    # inherit_env=False: the host environment is scrubbed from shell commands.
    result = backend.execute("printenv STIGMERGY_FACTORY_TEST_SECRET")
    assert "leaked" not in result.output


def test_workspace_backend_docker_settings_construct_docker_backend(
    monkeypatch: pytest.MonkeyPatch, _offline_settings, tmp_path: Path
) -> None:
    import workspace.paths as paths_module

    workspace = tmp_path / "project"
    workspace.mkdir()
    resolved = _set_root(monkeypatch, _offline_settings, workspace)
    monkeypatch.setattr(_offline_settings.st, "EXEC_BACKEND", "docker")
    monkeypatch.setattr(_offline_settings.st, "DOCKER_CONTAINER", "c9")
    monkeypatch.setattr(_offline_settings.st, "DOCKER_WORKDIR", "/work")
    monkeypatch.setattr(_offline_settings.st, "DOCKER_TIMEOUT_S", 42)

    captured: dict[str, object] = {}

    class _FakeDockerBackend:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

    monkeypatch.setattr(paths_module, "DockerExecBackend", _FakeDockerBackend)

    backend = workspace_backend()

    assert isinstance(backend, _FakeDockerBackend)
    assert captured == {
        "root_dir": resolved,
        "container": "c9",
        "workdir": "/work",
        "timeout": 42,
    }


def test_db_path_resolves_a_relative_path_under_the_workspace(
    monkeypatch: pytest.MonkeyPatch, _offline_settings, tmp_path: Path
) -> None:
    workspace = tmp_path / "project"
    resolved = _set_root(monkeypatch, _offline_settings, workspace)
    _set_db(monkeypatch, _offline_settings, ".stigmergy/stigmergy.db")

    assert db_path() == resolved / ".stigmergy" / "stigmergy.db"


def test_db_path_defaults_to_the_hidden_database_inside_the_workspace(
    monkeypatch: pytest.MonkeyPatch, _offline_settings, tmp_path: Path
) -> None:
    workspace = tmp_path / "project"
    resolved = _set_root(monkeypatch, _offline_settings, workspace)

    # The default DB_PATH setting is relative, so it sits hidden in the workspace.
    assert db_path() == resolved / ".stigmergy" / "stigmergy.db"


def test_db_path_returns_an_absolute_path_as_it_is(
    monkeypatch: pytest.MonkeyPatch, _offline_settings, tmp_path: Path
) -> None:
    workspace = tmp_path / "project"
    _set_root(monkeypatch, _offline_settings, workspace)
    outside = tmp_path / "elsewhere" / "data.db"
    _set_db(monkeypatch, _offline_settings, outside)

    # An absolute path names a place on purpose; the workspace does not annex it.
    assert db_path() == outside


def test_db_path_expands_a_tilde_to_the_home_directory(
    monkeypatch: pytest.MonkeyPatch, _offline_settings, tmp_path: Path
) -> None:
    _set_root(monkeypatch, _offline_settings, tmp_path / "project")
    _set_db(monkeypatch, _offline_settings, "~/stigmergy-test/db.sqlite")

    resolved = db_path()

    assert resolved == Path("~/stigmergy-test/db.sqlite").expanduser()
    assert resolved.is_absolute()


# ----- change primitives: build_change_record, stat_fingerprint -----


def test_build_change_record_create_has_dev_null_source_header() -> None:
    record = build_change_record("/docs/note.txt", None, "hello\n", tool="write_file")

    assert record == {
        "path": "/docs/note.txt",
        "tool": "write_file",
        "status": "created",
        "diff": "--- /dev/null\n+++ b/docs/note.txt\n@@ -0,0 +1 @@\n+hello",
    }


def test_build_change_record_modify_is_a_unified_diff() -> None:
    record = build_change_record(
        "/note.txt", "alpha\nbeta\n", "alpha\ngamma\n", tool="edit_file"
    )

    assert record is not None
    assert record["path"] == "/note.txt"
    assert record["tool"] == "edit_file"
    assert record["status"] == "modified"
    assert "--- a/note.txt" in record["diff"]
    assert "+++ b/note.txt" in record["diff"]
    assert "-beta" in record["diff"]
    assert "+gamma" in record["diff"]


def test_build_change_record_delete_has_dev_null_target_header() -> None:
    record = build_change_record("/note.txt", "bye\n", None, tool="delete")

    assert record is not None
    assert record["status"] == "deleted"
    assert "--- a/note.txt" in record["diff"]
    assert "+++ /dev/null" in record["diff"]
    assert "-bye" in record["diff"]


@pytest.mark.parametrize(
    ("before", "after", "verb", "sizes"),
    [
        (None, b"\x00\x01", "created", "0 -> 2"),
        (b"\x00\x01", b"\x00\x01\x02", "modified", "2 -> 3"),
        (b"\x00\x01", None, "deleted", "2 -> 0"),
    ],
    ids=["create", "modify", "delete"],
)
def test_build_change_record_binary_summary(
    before: bytes | None, after: bytes | None, verb: str, sizes: str
) -> None:
    record = build_change_record("/data.bin", before, after, tool="write_file")

    assert record is not None
    assert record["status"] == "binary"
    assert record["diff"] == f"Binary file /data.bin {verb}: {sizes} bytes"


def test_build_change_record_returns_none_for_no_change_or_empty_sides() -> None:
    assert build_change_record("/a.txt", None, None, tool="write_file") is None
    assert build_change_record("/a.txt", "same", "same", tool="edit_file") is None
    assert build_change_record("/a.txt", None, "", tool="write_file") is None
    assert build_change_record("/a.txt", "", None, tool="delete") is None


def test_build_change_record_truncates_a_large_diff_with_read_file_marker() -> None:
    after = "line\n" * 3000

    record = build_change_record("/big.txt", None, after, tool="write_file")

    assert record is not None
    assert record["status"] == "truncated"
    assert len(record["diff"]) <= MAX_DIFF_CHARS
    assert record["diff"].endswith(
        "[truncated: the change is too large to show in full; "
        "read the file to see the complete content]"
    )


def test_build_change_record_truncates_oversized_inputs() -> None:
    after = "x" * (MAX_DIFF_INPUT_CHARS + 100)

    record = build_change_record("/huge.txt", None, after, tool="write_file")

    assert record is not None
    assert record["status"] == "truncated"
    assert "read the file" in record["diff"]
    assert len(record["diff"]) <= MAX_DIFF_CHARS


def test_stat_fingerprint_returns_size_and_mtime_ns(tmp_path: Path) -> None:
    note = tmp_path / "note.txt"
    note.write_text("abc", encoding="utf-8")
    stat = note.stat()

    assert stat_fingerprint(note) == (stat.st_size, stat.st_mtime_ns)
    assert stat_fingerprint(str(note)) == (stat.st_size, stat.st_mtime_ns)
    assert stat_fingerprint(note) == (3, stat.st_mtime_ns)


def test_stat_fingerprint_is_none_for_missing_path(tmp_path: Path) -> None:
    assert stat_fingerprint(tmp_path / "missing.txt") is None


# ----- format_changes -----


_CHANGE_RECORDS = [
    {
        "path": "/a.txt",
        "tool": "write_file",
        "status": "created",
        "diff": "--- /dev/null\n+++ b/a.txt\n@@ -0,0 +1 @@\n+alpha",
    },
    {
        "path": "/b.txt",
        "tool": "edit_file",
        "status": "modified",
        "diff": "--- a/b.txt\n+++ b/b.txt\n@@ -1 +1 @@\n-old\n+new",
    },
]


def test_format_changes_empty_log_says_nothing_recorded() -> None:
    assert format_changes([]) == "No changes recorded."


def test_format_changes_renders_all_records_with_a_header() -> None:
    text = format_changes(_CHANGE_RECORDS)

    assert text.startswith("Changes 1-2 of 2")
    assert "[1] created /a.txt (write_file)" in text
    assert "[2] modified /b.txt (edit_file)" in text
    assert "+alpha" in text
    assert "more change(s)" not in text


def test_format_changes_filters_by_path_ignoring_leading_slash() -> None:
    for path in ("/b.txt", "b.txt"):
        text = format_changes(_CHANGE_RECORDS, path=path)
        assert f"Changes 1-1 of 1 (path={path})" in text
        assert "/b.txt" in text
        assert "/a.txt" not in text


def test_format_changes_reports_a_path_filter_with_no_matches() -> None:
    text = format_changes(_CHANGE_RECORDS, path="/missing.txt")

    assert text == "No changes recorded for path '/missing.txt'."


def test_format_changes_paginates_with_a_next_offset_footer() -> None:
    first = format_changes(_CHANGE_RECORDS, limit=1)
    assert first.startswith("Changes 1-1 of 2")
    assert "[1] created /a.txt" in first
    assert "[2]" not in first
    assert "1 more change(s); call read_changes with offset=1" in first

    second = format_changes(_CHANGE_RECORDS, offset=1, limit=1)
    assert second.startswith("Changes 2-2 of 2")
    assert "[2] modified /b.txt" in second
    assert "more change(s)" not in second


def test_format_changes_reports_an_exhausted_offset() -> None:
    text = format_changes(_CHANGE_RECORDS, offset=5)

    assert text == "No changes at offset 5 (2 recorded)."


def test_format_changes_clamps_a_huge_limit_to_the_cap() -> None:
    records = [
        {"path": f"/{index}.txt", "tool": "write_file", "status": "created", "diff": "+x"}
        for index in range(MAX_CHANGES_LIMIT + 10)
    ]

    text = format_changes(records, limit=10_000)

    assert f"Changes 1-{MAX_CHANGES_LIMIT} of {len(records)}" in text
    assert f"{len(records) - MAX_CHANGES_LIMIT} more change(s)" in text
    assert f"offset={MAX_CHANGES_LIMIT}" in text


@pytest.mark.parametrize("offset", [-1, -10])
def test_format_changes_rejects_a_negative_offset(offset: int) -> None:
    with pytest.raises(ValueError, match="offset"):
        format_changes(_CHANGE_RECORDS, offset=offset)


@pytest.mark.parametrize("offset", [True, False])
def test_format_changes_rejects_a_bool_offset(offset: bool) -> None:
    with pytest.raises(ValueError, match="offset"):
        format_changes(_CHANGE_RECORDS, offset=offset)


@pytest.mark.parametrize("limit", [0, -1, -10])
def test_format_changes_rejects_non_positive_limits(limit: int) -> None:
    with pytest.raises(ValueError, match="limit"):
        format_changes(_CHANGE_RECORDS, limit=limit)


@pytest.mark.parametrize("limit", [True, False])
def test_format_changes_rejects_a_bool_limit(limit: bool) -> None:
    with pytest.raises(ValueError, match="limit"):
        format_changes(_CHANGE_RECORDS, limit=limit)


def test_format_changes_bounds_output_and_names_the_next_offset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(workspace.formatting, "MAX_CHANGES_OUTPUT_CHARS", 400)
    records = [
        {"path": f"/{i}.txt", "tool": "write_file", "status": "created", "diff": "x" * 1000}
        for i in range(5)
    ]

    text = format_changes(records)

    assert "Changes 1-1 of 5" in text
    assert "/0.txt" in text
    assert "/1.txt" not in text
    assert "/4.txt" not in text
    assert "4 more change(s); call read_changes with offset=1" in text


def test_format_changes_caps_an_individually_oversized_diff() -> None:
    record = {
        "path": "/big.txt",
        "tool": "write_file",
        "status": "created",
        "diff": "x" * (MAX_DIFF_CHARS + 500),
    }

    text = format_changes([record])

    assert "[truncated]" in text
    # The rendered diff block is capped, not echoed in full.
    assert len(text) < MAX_DIFF_CHARS + 500 + 500


# ----- extract_changes -----


def _state_agent(values: Any) -> Any:
    class _Snapshot:
        pass

    snapshot = _Snapshot()
    snapshot.values = values

    class _Agent:
        def __init__(self) -> None:
            self.calls: list[Any] = []

        def get_state(self, config: Any) -> Any:
            self.calls.append(config)
            return snapshot

    return _Agent()


def test_extract_changes_reads_changes_from_a_successful_result() -> None:
    original = {"path": "/a.txt", "tool": "write_file", "status": "created", "diff": "+a"}
    result = {"changes": [original, "not-a-mapping", {"path": "/b.txt"}]}

    changes = extract_changes(None, None, result)

    assert changes == [original, {"path": "/b.txt"}]
    assert changes[0] is not original


def test_extract_changes_falls_back_to_get_state_when_result_lacks_changes() -> None:
    agent = _state_agent({"changes": [{"path": "/a.txt"}]})
    config = {"configurable": {"thread_id": "t"}}

    changes = extract_changes(agent, config, {"messages": []})

    assert changes == [{"path": "/a.txt"}]
    assert agent.calls == [config]


def test_extract_changes_reads_get_state_on_the_exception_path() -> None:
    agent = _state_agent({"changes": [{"path": "/partial.txt"}]})
    config = {"configurable": {"thread_id": "t"}}

    assert extract_changes(agent, config, None) == [{"path": "/partial.txt"}]
    assert extract_changes(agent, config) == [{"path": "/partial.txt"}]


def test_extract_changes_returns_empty_when_get_state_raises() -> None:
    class _ExplodingAgent:
        def get_state(self, config: Any) -> Any:
            raise RuntimeError("state unavailable")

    assert extract_changes(_ExplodingAgent(), {"configurable": {"thread_id": "t"}}) == []


def test_extract_changes_returns_empty_for_missing_or_foreign_agents() -> None:
    assert extract_changes(None) == []
    assert extract_changes(None, {"configurable": {"thread_id": "t"}}, None) == []
    assert extract_changes(object(), {"configurable": {"thread_id": "t"}}) == []
    assert extract_changes(object(), None) == []
    assert extract_changes(_state_agent({"changes": "not-a-list"}), {"x": 1}) == []
    assert extract_changes(_state_agent(None), {"x": 1}) == []
    assert extract_changes(_state_agent(["changes"]), {"x": 1}) == []
