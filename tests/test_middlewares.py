"""Shared workspace middleware: read cache and change recording.

Every test binds a real ``FilesystemBackend`` rooted at ``tmp_path`` so the
middleware's stat fingerprints and local-path resolution run against real files
without touching the configured workspace or settings.
"""

from __future__ import annotations

import operator
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any, get_type_hints

import pytest
from deepagents.backends.filesystem import FilesystemBackend
from langchain.agents.middleware import ToolCallRequest, TodoListMiddleware
from langchain_core.messages import ToolMessage
from langgraph.types import Command

import middlewares
import middlewares.changes
import middlewares.read_cache
from middlewares import (
    PLANNER_FILESYSTEM_TOOLS,
    READ_ANNOTATION_KEY,
    RESTRICTED_FILESYSTEM_TOOLS,
    ChangeMiddleware,
    ChangesState,
    ReadCacheMiddleware,
    restricted_filesystem_middleware,
    workspace_middlewares,
)
from workspace import (
    MAX_DIFF_CHARS,
    MAX_DIFF_INPUT_CHARS,
    MAX_CHANGES_LIMIT,
    format_changes,
    stat_fingerprint,
)


def _request(
    name: str,
    args: dict[str, Any],
    *,
    state: dict[str, Any] | None = None,
    call_id: str = "call-1",
) -> ToolCallRequest:
    return ToolCallRequest(
        tool_call={"name": name, "args": args, "id": call_id},
        tool=None,
        state=state if state is not None else {"messages": []},
        runtime=None,
    )


def _tool_message(
    content: Any,
    *,
    call_id: str = "call-1",
    name: str = "read_file",
    status: str = "success",
    additional_kwargs: dict[str, Any] | None = None,
) -> ToolMessage:
    return ToolMessage(
        content=content,
        tool_call_id=call_id,
        name=name,
        status=status,
        additional_kwargs=dict(additional_kwargs or {}),
    )


def _annotated_read(
    path: str,
    offset: int,
    limit: int,
    stat: tuple[int, int] | list[int],
    content: str = "alpha\n",
    *,
    call_id: str = "prev-read",
) -> ToolMessage:
    return _tool_message(
        content,
        call_id=call_id,
        additional_kwargs={
            READ_ANNOTATION_KEY: {
                "path": path,
                "offset": offset,
                "limit": limit,
                "stat": list(stat) if isinstance(stat, tuple) else stat,
            }
        },
    )


def _annotated(result: Any) -> ToolMessage:
    if isinstance(result, Command):
        messages = result.update["messages"]
        message = messages[0] if isinstance(messages, list) else messages
    else:
        message = result
    assert isinstance(message, ToolMessage)
    return message


def _read_middleware(tmp_path: Path) -> ReadCacheMiddleware:
    middleware = ReadCacheMiddleware()
    middleware.bind_backend(FilesystemBackend(root_dir=tmp_path, virtual_mode=True))
    return middleware


def _change_middleware(tmp_path: Path) -> ChangeMiddleware:
    middleware = ChangeMiddleware()
    middleware.bind_backend(FilesystemBackend(root_dir=tmp_path, virtual_mode=True))
    return middleware


def _read_handler(
    calls: list[dict[str, Any]],
    content: Any = "alpha\n",
):
    def handler(request: ToolCallRequest) -> ToolMessage:
        calls.append(dict(request.tool_call["args"]))
        return _tool_message(
            content,
            call_id=str(request.tool_call.get("id", "")),
            name="read_file",
        )

    return handler


def _mutating_handler(
    action: Callable[[dict[str, Any]], None],
    *,
    return_command: bool = False,
    command_extra: dict[str, Any] | None = None,
    status: str = "success",
):
    def handler(request: ToolCallRequest) -> Any:
        action(request.tool_call["args"])
        message = _tool_message(
            "ok" if status == "success" else "failed",
            call_id=str(request.tool_call.get("id", "")),
            name=request.tool_call["name"],
            status=status,
        )
        if return_command:
            update: dict[str, Any] = {"messages": [message]}
            if command_extra:
                update.update(command_extra)
            return Command(update=update)
        return message

    return handler


def _records(result: Any) -> list[dict[str, Any]]:
    assert isinstance(result, Command), result
    assert isinstance(result.update, dict)
    assert "messages" in result.update
    return result.update["changes"]


# ----- ReadCacheMiddleware: annotations and cache hits -----


def test_successful_read_is_annotated_with_path_window_and_stat(
    tmp_path: Path,
) -> None:
    note = tmp_path / "note.txt"
    note.write_text("alpha\n", encoding="utf-8")
    fingerprint = stat_fingerprint(note)
    assert fingerprint is not None
    calls: list[dict[str, Any]] = []
    middleware = _read_middleware(tmp_path)

    result = middleware.wrap_tool_call(
        _request("read_file", {"file_path": "note.txt"}), _read_handler(calls)
    )

    message = _annotated(result)
    annotation = message.additional_kwargs[READ_ANNOTATION_KEY]
    assert annotation == {
        "path": "/note.txt",
        "offset": 0,
        "limit": 1000,
        "stat": fingerprint,
    }
    # Only the raw stat fingerprint; no content hashing or digests are stored.
    assert set(annotation) == {"path", "offset", "limit", "stat"}
    assert annotation["stat"][0] == note.stat().st_size
    assert annotation["stat"][1] == note.stat().st_mtime_ns
    assert len(calls) == 1


def test_annotation_is_preserved_inside_a_handler_command(tmp_path: Path) -> None:
    (tmp_path / "note.txt").write_text("alpha\n", encoding="utf-8")
    middleware = _read_middleware(tmp_path)

    def handler(request: ToolCallRequest) -> Command:
        message = _tool_message("alpha\n", call_id="call-1")
        return Command(update={"messages": [message], "other": "kept"})

    result = middleware.wrap_tool_call(
        _request("read_file", {"file_path": "note.txt"}), handler
    )

    assert isinstance(result, Command)
    assert result.update["other"] == "kept"
    message = _annotated(result)
    assert READ_ANNOTATION_KEY in message.additional_kwargs


def test_repeat_identical_read_returns_stub_and_calls_handler_once(
    tmp_path: Path,
) -> None:
    note = tmp_path / "note.txt"
    note.write_text("alpha\n", encoding="utf-8")
    fingerprint = stat_fingerprint(note)
    assert fingerprint is not None
    calls: list[dict[str, Any]] = []
    middleware = _read_middleware(tmp_path)
    previous = _annotated_read("/note.txt", 0, 1000, fingerprint, "alpha\n")

    result = middleware.wrap_tool_call(
        _request(
            "read_file",
            {"file_path": "note.txt"},
            state={"messages": [previous]},
            call_id="call-2",
        ),
        _read_handler(calls),
    )

    assert isinstance(result, ToolMessage)
    assert calls == []  # handler never invoked
    assert "Already read /note.txt" in result.content
    assert "unchanged" in result.content
    assert "alpha" not in result.content
    assert result.tool_call_id == "call-2"
    assert READ_ANNOTATION_KEY not in result.additional_kwargs


def test_different_offset_or_limit_reads_for_real(tmp_path: Path) -> None:
    note = tmp_path / "note.txt"
    note.write_text("alpha\n", encoding="utf-8")
    fingerprint = stat_fingerprint(note)
    assert fingerprint is not None
    middleware = _read_middleware(tmp_path)

    for args in (
        {"file_path": "note.txt", "offset": 10, "limit": 1000},
        {"file_path": "note.txt", "offset": 0, "limit": 500},
    ):
        calls: list[dict[str, Any]] = []
        previous = _annotated_read("/note.txt", 0, 1000, fingerprint)
        result = middleware.wrap_tool_call(
            _request("read_file", args, state={"messages": [previous]}),
            _read_handler(calls),
        )
        assert len(calls) == 1, args
        assert isinstance(result, ToolMessage)
        assert "Already read" not in result.content


def test_omitted_defaults_and_explicit_defaults_hit_the_same_cache_entry(
    tmp_path: Path,
) -> None:
    note = tmp_path / "note.txt"
    note.write_text("alpha\n", encoding="utf-8")
    middleware = _read_middleware(tmp_path)

    first_calls: list[dict[str, Any]] = []
    first = middleware.wrap_tool_call(
        _request("read_file", {"file_path": "note.txt"}), _read_handler(first_calls)
    )
    previous = _annotated(first)
    assert len(first_calls) == 1
    assert previous.additional_kwargs[READ_ANNOTATION_KEY]["offset"] == 0
    assert previous.additional_kwargs[READ_ANNOTATION_KEY]["limit"] == 1000

    second_calls: list[dict[str, Any]] = []
    second = middleware.wrap_tool_call(
        _request(
            "read_file",
            {"file_path": "note.txt", "offset": 0, "limit": 1000},
            state={"messages": [previous]},
        ),
        _read_handler(second_calls),
    )
    assert second_calls == []
    assert isinstance(second, ToolMessage)
    assert "Already read /note.txt (offset=0, limit=1000)" in second.content


def test_explicit_defaults_then_omitted_defaults_hit_the_cache(tmp_path: Path) -> None:
    note = tmp_path / "note.txt"
    note.write_text("alpha\n", encoding="utf-8")
    middleware = _read_middleware(tmp_path)

    first_calls: list[dict[str, Any]] = []
    first = middleware.wrap_tool_call(
        _request(
            "read_file", {"file_path": "note.txt", "offset": 0, "limit": 1000}
        ),
        _read_handler(first_calls),
    )
    previous = _annotated(first)
    second_calls: list[dict[str, Any]] = []
    second = middleware.wrap_tool_call(
        _request(
            "read_file",
            {"file_path": "note.txt"},
            state={"messages": [previous]},
        ),
        _read_handler(second_calls),
    )

    assert len(first_calls) == 1
    assert second_calls == []
    assert isinstance(second, ToolMessage)
    assert "Already read" in second.content


def test_equivalent_virtual_paths_share_one_cache_entry(tmp_path: Path) -> None:
    (tmp_path / "foo").write_text("content\n", encoding="utf-8")
    middleware = _read_middleware(tmp_path)

    first_calls: list[dict[str, Any]] = []
    first = middleware.wrap_tool_call(
        _request("read_file", {"file_path": "foo"}), _read_handler(first_calls)
    )
    previous = _annotated(first)
    assert previous.additional_kwargs[READ_ANNOTATION_KEY]["path"] == "/foo"

    for variant in ("/foo", "./foo"):
        calls: list[dict[str, Any]] = []
        result = middleware.wrap_tool_call(
            _request(
                "read_file",
                {"file_path": variant},
                state={"messages": [previous]},
            ),
            _read_handler(calls),
        )
        assert calls == [], variant
        assert isinstance(result, ToolMessage)
        assert "Already read /foo" in result.content


def test_changed_file_reads_fresh_content_with_a_notice(tmp_path: Path) -> None:
    note = tmp_path / "note.txt"
    note.write_text("alpha\n", encoding="utf-8")
    old_stat = stat_fingerprint(note)
    assert old_stat is not None
    note.write_text("alpha beta gamma\n", encoding="utf-8")
    new_stat = stat_fingerprint(note)
    assert new_stat != old_stat
    middleware = _read_middleware(tmp_path)
    calls: list[dict[str, Any]] = []
    previous = _annotated_read("/note.txt", 0, 1000, old_stat, "alpha\n")

    result = middleware.wrap_tool_call(
        _request(
            "read_file",
            {"file_path": "note.txt"},
            state={"messages": [previous]},
        ),
        _read_handler(calls, "alpha beta gamma\n"),
    )

    message = _annotated(result)
    assert len(calls) == 1
    assert message.content.startswith(
        "Note: this file changed since the previous read"
    )
    assert "alpha beta gamma" in message.content
    assert message.additional_kwargs[READ_ANNOTATION_KEY]["stat"] == new_stat


# ----- ReadCacheMiddleware: what must not be annotated or cached -----


@pytest.mark.parametrize(
    "message",
    [
        _tool_message("no such file", status="error"),
        _tool_message(
            "binary payload",
            additional_kwargs={"read_file_media_type": "application/octet-stream"},
        ),
        _tool_message(
            "image payload",
            additional_kwargs={"read_file_media_type": "image/png"},
        ),
        _tool_message([{"type": "image", "source_type": "base64", "data": "AA=="}]),
    ],
    ids=["error", "binary", "media", "non-text-blocks"],
)
def test_error_binary_and_media_results_are_not_annotated(
    tmp_path: Path, message: ToolMessage
) -> None:
    (tmp_path / "note.txt").write_text("alpha\n", encoding="utf-8")
    middleware = _read_middleware(tmp_path)

    result = middleware.wrap_tool_call(
        _request("read_file", {"file_path": "note.txt"}),
        lambda request: message,
    )

    assert result is message
    assert READ_ANNOTATION_KEY not in _annotated(result).additional_kwargs


def test_oversized_file_result_is_not_annotated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "note.txt").write_text("x" * 50, encoding="utf-8")
    monkeypatch.setattr(middlewares.read_cache, "MAX_CACHED_FILE_BYTES", 10)
    middleware = _read_middleware(tmp_path)
    calls: list[dict[str, Any]] = []

    result = middleware.wrap_tool_call(
        _request("read_file", {"file_path": "note.txt"}), _read_handler(calls)
    )

    assert len(calls) == 1
    assert READ_ANNOTATION_KEY not in _annotated(result).additional_kwargs


@pytest.mark.parametrize(
    "notice",
    [
        "\n\n[Output was truncated due to size limits. The file content is very large.]",
        "\n\n[Output was truncated due to context window size limits. The full content is at /note.txt.]",
        "line one\n... [5 lines truncated] ...\nline two",
        "\n\n[200 chars clipped] tail",
    ],
    ids=["tool-truncation", "overflow-clip", "line-eviction", "chars-clipped"],
)
def test_truncated_read_results_are_not_annotated(
    tmp_path: Path, notice: str
) -> None:
    (tmp_path / "note.txt").write_text("alpha\n", encoding="utf-8")
    middleware = _read_middleware(tmp_path)
    calls: list[dict[str, Any]] = []

    result = middleware.wrap_tool_call(
        _request("read_file", {"file_path": "note.txt"}),
        _read_handler(calls, "partial content" + notice),
    )

    assert len(calls) == 1
    assert READ_ANNOTATION_KEY not in _annotated(result).additional_kwargs


def test_prior_annotated_message_with_overflow_notice_is_not_a_cache_hit(
    tmp_path: Path,
) -> None:
    note = tmp_path / "note.txt"
    note.write_text("alpha\n", encoding="utf-8")
    fingerprint = stat_fingerprint(note)
    assert fingerprint is not None
    middleware = _read_middleware(tmp_path)
    clipped = _annotated_read(
        "/note.txt",
        0,
        1000,
        fingerprint,
        "partial\n\n[Output was truncated due to context window size limits. "
        "The full content is at /note.txt.]",
    )
    calls: list[dict[str, Any]] = []

    result = middleware.wrap_tool_call(
        _request(
            "read_file",
            {"file_path": "note.txt"},
            state={"messages": [clipped]},
        ),
        _read_handler(calls),
    )

    assert len(calls) == 1
    assert isinstance(result, ToolMessage)
    assert "Already read" not in result.content


def test_error_annotated_previous_message_is_ignored(tmp_path: Path) -> None:
    note = tmp_path / "note.txt"
    note.write_text("alpha\n", encoding="utf-8")
    fingerprint = stat_fingerprint(note)
    assert fingerprint is not None
    previous = _annotated_read("/note.txt", 0, 1000, fingerprint)
    previous = previous.model_copy(update={"status": "error"})
    middleware = _read_middleware(tmp_path)
    calls: list[dict[str, Any]] = []

    result = middleware.wrap_tool_call(
        _request(
            "read_file",
            {"file_path": "note.txt"},
            state={"messages": [previous]},
        ),
        _read_handler(calls),
    )

    assert len(calls) == 1
    assert "Already read" not in _annotated(result).content


def test_missing_previous_message_or_removed_annotation_reads_normally(
    tmp_path: Path,
) -> None:
    (tmp_path / "note.txt").write_text("alpha\n", encoding="utf-8")
    middleware = _read_middleware(tmp_path)

    # No earlier read at all.
    calls: list[dict[str, Any]] = []
    middleware.wrap_tool_call(
        _request("read_file", {"file_path": "note.txt"}), _read_handler(calls)
    )
    assert len(calls) == 1

    # A prior result whose annotation was stripped (e.g. summarised message).
    stripped = _tool_message("older summary of the file")
    calls = []
    result = middleware.wrap_tool_call(
        _request(
            "read_file",
            {"file_path": "note.txt"},
            state={"messages": [stripped]},
        ),
        _read_handler(calls),
    )
    assert len(calls) == 1
    assert "Already read" not in _annotated(result).content


def test_prior_stub_is_not_content_and_earlier_annotation_still_counts(
    tmp_path: Path,
) -> None:
    note = tmp_path / "note.txt"
    note.write_text("alpha\n", encoding="utf-8")
    fingerprint = stat_fingerprint(note)
    assert fingerprint is not None
    middleware = _read_middleware(tmp_path)
    stub = _tool_message(
        "Already read /note.txt (offset=0, limit=1000) and the file is unchanged."
    )

    # A stub alone has no annotation and must not suppress a real read.
    calls: list[dict[str, Any]] = []
    result = middleware.wrap_tool_call(
        _request(
            "read_file",
            {"file_path": "note.txt"},
            state={"messages": [stub]},
        ),
        _read_handler(calls),
    )
    assert len(calls) == 1
    assert "Already read" not in _annotated(result).content

    # An annotated earlier result is still usable even with a later stub.
    annotated = _annotated_read("/note.txt", 0, 1000, fingerprint)
    calls = []
    result = middleware.wrap_tool_call(
        _request(
            "read_file",
            {"file_path": "note.txt"},
            state={"messages": [annotated, stub]},
        ),
        _read_handler(calls),
    )
    assert calls == []
    assert isinstance(result, ToolMessage)
    assert "Already read /note.txt" in result.content


def test_non_local_backend_passes_read_through_untouched(tmp_path: Path) -> None:
    (tmp_path / "note.txt").write_text("alpha\n", encoding="utf-8")
    middleware = ReadCacheMiddleware()
    middleware.bind_backend(object())  # not a FilesystemBackend
    calls: list[dict[str, Any]] = []

    result = middleware.wrap_tool_call(
        _request("read_file", {"file_path": "note.txt"}), _read_handler(calls)
    )

    assert len(calls) == 1
    assert isinstance(result, ToolMessage)
    assert READ_ANNOTATION_KEY not in result.additional_kwargs


def test_non_read_file_tools_bypass_the_read_cache(tmp_path: Path) -> None:
    middleware = _read_middleware(tmp_path)
    marker = _tool_message("ok", name="write_file")

    result = middleware.wrap_tool_call(
        _request("write_file", {"file_path": "note.txt", "content": "x"}),
        lambda request: marker,
    )

    assert result is marker


# ----- ChangeMiddleware: single-file mutations -----


def test_write_file_create_returns_command_with_created_record(tmp_path: Path) -> None:
    middleware = _change_middleware(tmp_path)

    def action(args: dict[str, Any]) -> None:
        (tmp_path / "note.txt").write_text("hello\n", encoding="utf-8")

    result = middleware.wrap_tool_call(
        _request("write_file", {"file_path": "note.txt"}), _mutating_handler(action)
    )

    records = _records(result)
    assert len(records) == 1
    record = records[0]
    assert record["path"] == "/note.txt"
    assert record["tool"] == "write_file"
    assert record["status"] == "created"
    assert "--- /dev/null" in record["diff"]
    assert "+++ b/note.txt" in record["diff"]
    assert "+hello" in record["diff"]


def test_edit_file_modify_records_modified_diff(tmp_path: Path) -> None:
    (tmp_path / "note.txt").write_text("old\n", encoding="utf-8")
    middleware = _change_middleware(tmp_path)

    def action(args: dict[str, Any]) -> None:
        (tmp_path / "note.txt").write_text("new\n", encoding="utf-8")

    result = middleware.wrap_tool_call(
        _request("edit_file", {"file_path": "note.txt"}), _mutating_handler(action)
    )

    record = _records(result)[0]
    assert record["path"] == "/note.txt"
    assert record["tool"] == "edit_file"
    assert record["status"] == "modified"
    assert "--- a/note.txt" in record["diff"]
    assert "+++ b/note.txt" in record["diff"]
    assert "-old" in record["diff"]
    assert "+new" in record["diff"]


def test_truncate_to_empty_records_a_modified_diff(tmp_path: Path) -> None:
    (tmp_path / "note.txt").write_text("old\n", encoding="utf-8")
    middleware = _change_middleware(tmp_path)

    def action(args: dict[str, Any]) -> None:
        (tmp_path / "note.txt").write_text("", encoding="utf-8")

    result = middleware.wrap_tool_call(
        _request("write_file", {"file_path": "note.txt"}), _mutating_handler(action)
    )

    record = _records(result)[0]
    assert record["status"] == "modified"
    assert "-old" in record["diff"]


def test_delete_records_deleted_record_with_dev_null_header(tmp_path: Path) -> None:
    note = tmp_path / "note.txt"
    note.write_text("bye\n", encoding="utf-8")
    middleware = _change_middleware(tmp_path)

    def action(args: dict[str, Any]) -> None:
        note.unlink()

    result = middleware.wrap_tool_call(
        _request("delete", {"file_path": "note.txt"}), _mutating_handler(action)
    )

    record = _records(result)[0]
    assert record["path"] == "/note.txt"
    assert record["tool"] == "delete"
    assert record["status"] == "deleted"
    assert "--- a/note.txt" in record["diff"]
    assert "+++ /dev/null" in record["diff"]
    assert "-bye" in record["diff"]


@pytest.mark.parametrize(
    ("tool", "before", "after", "verb"),
    [
        ("write_file", None, b"\x00\x01", "created"),
        ("write_file", b"\x00", b"\x00\x01\x02", "modified"),
        ("delete", b"\x00\x01", None, "deleted"),
    ],
    ids=["binary-create", "binary-modify", "binary-delete"],
)
def test_binary_mutations_record_a_binary_summary(
    tmp_path: Path,
    tool: str,
    before: bytes | None,
    after: bytes | None,
    verb: str,
) -> None:
    path = tmp_path / "data.bin"
    if before is not None:
        path.write_bytes(before)
    middleware = _change_middleware(tmp_path)

    def action(args: dict[str, Any]) -> None:
        if after is None:
            path.unlink()
        else:
            path.write_bytes(after)

    result = middleware.wrap_tool_call(
        _request(tool, {"file_path": "data.bin"}), _mutating_handler(action)
    )

    record = _records(result)[0]
    assert record["status"] == "binary"
    assert f"Binary file /data.bin {verb}:" in record["diff"]
    assert f"{0 if before is None else len(before)} -> {0 if after is None else len(after)} bytes" in record["diff"]


def test_handler_command_keeps_existing_update_keys_and_merges_changes(
    tmp_path: Path,
) -> None:
    middleware = _change_middleware(tmp_path)
    existing = {"path": "/earlier.txt", "tool": "write_file", "status": "created", "diff": "+x"}
    message = _tool_message("ok", name="write_file", call_id="call-1")

    def action(args: dict[str, Any]) -> None:
        (tmp_path / "note.txt").write_text("hello\n", encoding="utf-8")

    def handler(request: ToolCallRequest) -> Command:
        action(request.tool_call["args"])
        return Command(
            update={"messages": [message], "changes": [existing], "extra": 1}
        )

    result = middleware.wrap_tool_call(
        _request("write_file", {"file_path": "note.txt"}), handler
    )

    assert isinstance(result, Command)
    assert result.update["extra"] == 1
    assert result.update["messages"] == [message]
    assert result.update["changes"][0] == existing
    assert result.update["changes"][1]["path"] == "/note.txt"


def test_two_mutations_accumulate_through_the_changes_reducer(
    tmp_path: Path,
) -> None:
    middleware = _change_middleware(tmp_path)
    hint = get_type_hints(ChangesState, include_extras=True)["changes"]
    assert operator.add in hint.__metadata__

    first = middleware.wrap_tool_call(
        _request(
            "write_file",
            {"file_path": "a.txt"},
            call_id="call-a",
        ),
        _mutating_handler(
            lambda args: (tmp_path / "a.txt").write_text("a\n", encoding="utf-8")
        ),
    )
    second = middleware.wrap_tool_call(
        _request(
            "write_file",
            {"file_path": "b.txt"},
            call_id="call-b",
        ),
        _mutating_handler(
            lambda args: (tmp_path / "b.txt").write_text("b\n", encoding="utf-8")
        ),
    )

    accumulated: list[dict[str, Any]] = []
    for update in (first.update, second.update):
        accumulated = operator.add(accumulated, update["changes"])
    assert [record["path"] for record in accumulated] == ["/a.txt", "/b.txt"]


def test_failed_mutation_result_is_not_recorded(tmp_path: Path) -> None:
    middleware = _change_middleware(tmp_path)

    result = middleware.wrap_tool_call(
        _request("write_file", {"file_path": "note.txt"}),
        _mutating_handler(
            lambda args: (tmp_path / "note.txt").write_text("x", encoding="utf-8"),
            status="error",
        ),
    )

    assert isinstance(result, ToolMessage)
    assert result.status == "error"
    assert not isinstance(result, Command)


def test_raising_handler_propagates_and_records_nothing(tmp_path: Path) -> None:
    middleware = _change_middleware(tmp_path)

    def handler(request: ToolCallRequest) -> Any:
        raise RuntimeError("tool exploded")

    with pytest.raises(RuntimeError, match="tool exploded"):
        middleware.wrap_tool_call(
            _request("write_file", {"file_path": "note.txt"}), handler
        )


def test_large_diff_is_truncated_with_a_read_file_marker(tmp_path: Path) -> None:
    middleware = _change_middleware(tmp_path)
    big = "line\n" * 3000
    assert len(big) > MAX_DIFF_CHARS

    result = middleware.wrap_tool_call(
        _request("write_file", {"file_path": "big.txt"}),
        _mutating_handler(
            lambda args: (tmp_path / "big.txt").write_text(big, encoding="utf-8")
        ),
    )

    record = _records(result)[0]
    assert record["status"] == "truncated"
    assert len(record["diff"]) <= MAX_DIFF_CHARS
    assert "read the file" in record["diff"]


def test_capture_failure_before_does_not_break_the_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    middleware = _change_middleware(tmp_path)

    def explode(path: Path) -> tuple[bool, str | bytes | None]:
        raise RuntimeError("capture failed")

    monkeypatch.setattr(middlewares.changes, "_capture_content", explode)

    result = middleware.wrap_tool_call(
        _request("write_file", {"file_path": "note.txt"}),
        _mutating_handler(
            lambda args: (tmp_path / "note.txt").write_text("written\n", encoding="utf-8")
        ),
    )

    assert isinstance(result, ToolMessage)
    assert result.status == "success"
    assert (tmp_path / "note.txt").read_text(encoding="utf-8") == "written\n"


def test_capture_failure_after_does_not_break_the_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "note.txt").write_text("old\n", encoding="utf-8")
    middleware = _change_middleware(tmp_path)
    calls = {"n": 0}

    def capture(path: Path) -> tuple[bool, str | bytes | None]:
        calls["n"] += 1
        if calls["n"] == 1:
            return True, "old\n"
        raise RuntimeError("after failed")

    monkeypatch.setattr(middlewares.changes, "_capture_content", capture)

    result = middleware.wrap_tool_call(
        _request("write_file", {"file_path": "note.txt"}),
        _mutating_handler(
            lambda args: (tmp_path / "note.txt").write_text("new\n", encoding="utf-8")
        ),
    )

    assert isinstance(result, ToolMessage)
    assert calls["n"] == 2
    assert (tmp_path / "note.txt").read_text(encoding="utf-8") == "new\n"


def test_diff_failure_does_not_break_the_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    middleware = _change_middleware(tmp_path)

    def explode(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("diff failed")

    monkeypatch.setattr(middlewares.changes, "build_change_record", explode)

    result = middleware.wrap_tool_call(
        _request("write_file", {"file_path": "note.txt"}),
        _mutating_handler(
            lambda args: (tmp_path / "note.txt").write_text("written\n", encoding="utf-8")
        ),
    )

    assert isinstance(result, ToolMessage)
    assert (tmp_path / "note.txt").read_text(encoding="utf-8") == "written\n"


def test_mutation_invalidates_a_cached_read_of_the_same_range(tmp_path: Path) -> None:
    note = tmp_path / "note.txt"
    note.write_text("alpha\n", encoding="utf-8")
    read_middleware = _read_middleware(tmp_path)
    change_middleware = _change_middleware(tmp_path)
    read_calls: list[dict[str, Any]] = []

    first_read = read_middleware.wrap_tool_call(
        _request("read_file", {"file_path": "note.txt"}), _read_handler(read_calls)
    )
    annotated = _annotated(first_read)
    assert len(read_calls) == 1

    mutation = change_middleware.wrap_tool_call(
        _request("write_file", {"file_path": "note.txt"}),
        _mutating_handler(
            lambda args: note.write_text("beta longer content\n", encoding="utf-8")
        ),
    )
    assert len(_records(mutation)) == 1

    second_read = read_middleware.wrap_tool_call(
        _request(
            "read_file",
            {"file_path": "note.txt"},
            state={"messages": [annotated]},
        ),
        _read_handler(read_calls, "beta longer content\n"),
    )

    assert len(read_calls) == 2
    message = _annotated(second_read)
    assert "changed since the previous read" in message.content
    assert "beta longer content" in message.content


@pytest.mark.parametrize("file_path", ["note.txt", "./note.txt"])
def test_path_normalisation_records_slash_path_findable_by_filter(
    tmp_path: Path, file_path: str
) -> None:
    middleware = _change_middleware(tmp_path)

    result = middleware.wrap_tool_call(
        _request("write_file", {"file_path": file_path}),
        _mutating_handler(
            lambda args: (tmp_path / "note.txt").write_text("hello\n", encoding="utf-8")
        ),
    )

    record = _records(result)[0]
    assert record["path"] == "/note.txt"
    formatted = format_changes([record], path="/note.txt")
    assert "created /note.txt" in formatted


# ----- ChangeMiddleware: recursive directory delete -----


def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "tree"
    (root / "sub").mkdir(parents=True)
    (root / "empty").mkdir()
    (root / "b.txt").write_text("b\n", encoding="utf-8")
    (root / "sub" / "a.txt").write_text("a\n", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    (root / "link.txt").symlink_to(outside)
    return root


def test_recursive_directory_delete_records_one_deleted_record_per_file(
    tmp_path: Path,
) -> None:
    root = _tree(tmp_path)
    middleware = _change_middleware(tmp_path)

    result = middleware.wrap_tool_call(
        _request("delete", {"file_path": "tree"}),
        _mutating_handler(lambda args: shutil.rmtree(root)),
    )

    records = _records(result)
    assert {record["path"] for record in records} == {
        "/tree/b.txt",
        "/tree/sub/a.txt",
    }
    assert all(record["status"] == "deleted" for record in records)
    assert all(record["tool"] == "delete" for record in records)
    assert all("+++ /dev/null" in record["diff"] for record in records)
    assert not root.exists()


def test_deleting_an_empty_directory_records_nothing(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    middleware = _change_middleware(tmp_path)

    result = middleware.wrap_tool_call(
        _request("delete", {"file_path": "empty"}),
        _mutating_handler(lambda args: (tmp_path / "empty").rmdir()),
    )

    assert isinstance(result, ToolMessage)
    assert not isinstance(result, Command)


def test_capture_failure_inside_deleted_directory_does_not_block_the_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _tree(tmp_path)
    middleware = _change_middleware(tmp_path)

    def explode(path: Path) -> tuple[bool, str | bytes | None]:
        raise RuntimeError("capture failed")

    monkeypatch.setattr(middlewares.changes, "_capture_content", explode)

    result = middleware.wrap_tool_call(
        _request("delete", {"file_path": "tree"}),
        _mutating_handler(lambda args: shutil.rmtree(root)),
    )

    assert isinstance(result, ToolMessage)
    assert result.status == "success"
    assert not root.exists()


def test_non_local_backend_passes_mutations_through(tmp_path: Path) -> None:
    middleware = ChangeMiddleware()
    middleware.bind_backend(object())
    marker = _tool_message("ok", name="write_file")

    result = middleware.wrap_tool_call(
        _request("write_file", {"file_path": "note.txt"}),
        lambda request: marker,
    )

    assert result is marker


# ----- workspace_middlewares factory -----


def test_workspace_middlewares_returns_todo_read_cache_and_change() -> None:
    middlewares_list = workspace_middlewares()

    assert isinstance(middlewares_list[0], TodoListMiddleware)
    assert isinstance(middlewares_list[1], ReadCacheMiddleware)
    assert isinstance(middlewares_list[2], ChangeMiddleware)
    assert [type(item).__name__ for item in middlewares_list] == [
        "TodoListMiddleware",
        "ReadCacheMiddleware",
        "ChangeMiddleware",
    ]


def test_workspace_middlewares_returns_fresh_instances_each_call() -> None:
    first = workspace_middlewares()
    second = workspace_middlewares()

    assert first is not second
    assert all(a is not b for a, b in zip(first, second))


def test_changes_state_declares_the_append_reducer() -> None:
    hint = get_type_hints(ChangesState, include_extras=True)["changes"]

    assert operator.add in hint.__metadata__


def test_input_size_above_diff_input_limit_is_truncated(
    tmp_path: Path,
) -> None:
    middleware = _change_middleware(tmp_path)
    huge = "x" * (MAX_DIFF_INPUT_CHARS + 100)

    result = middleware.wrap_tool_call(
        _request("write_file", {"file_path": "huge.txt"}),
        _mutating_handler(
            lambda args: (tmp_path / "huge.txt").write_text(huge, encoding="utf-8")
        ),
    )

    record = _records(result)[0]
    assert record["status"] == "truncated"
    assert "read the file" in record["diff"]


def test_format_changes_default_limit_is_at_most_max() -> None:
    record = {"path": "/a.txt", "tool": "write_file", "status": "created", "diff": "+a"}
    records = [dict(record, path=f"/{i}.txt") for i in range(MAX_CHANGES_LIMIT + 5)]

    text = format_changes(records, limit=10_000)

    assert f"Changes 1-{MAX_CHANGES_LIMIT} of {len(records)}" in text


def test_restricted_filesystem_middleware_default_exposes_only_six_tools(
    tmp_path: Path,
) -> None:
    backend = FilesystemBackend(root_dir=tmp_path)
    middleware = restricted_filesystem_middleware(backend)

    names = {tool.name for tool in middleware.tools}

    assert names == set(RESTRICTED_FILESYSTEM_TOOLS)
    assert len(names) == 6
    assert "execute" not in names
    assert "delete" not in names


def test_restricted_filesystem_middleware_planner_allowlist_adds_execute_only(
    tmp_path: Path,
) -> None:
    backend = FilesystemBackend(root_dir=tmp_path)
    middleware = restricted_filesystem_middleware(backend, tools=PLANNER_FILESYSTEM_TOOLS)

    names = {tool.name for tool in middleware.tools}

    assert names == set(RESTRICTED_FILESYSTEM_TOOLS) | {"execute"}
    assert "execute" in names
    assert "delete" not in names


def test_restricted_filesystem_middleware_default_is_unaffected_by_planner_call(
    tmp_path: Path,
) -> None:
    backend = FilesystemBackend(root_dir=tmp_path)
    restricted_filesystem_middleware(backend, tools=PLANNER_FILESYSTEM_TOOLS)

    names = {tool.name for tool in restricted_filesystem_middleware(backend).tools}

    assert "execute" not in names
    assert "delete" not in names
    assert set(RESTRICTED_FILESYSTEM_TOOLS) == names
