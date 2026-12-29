"""Read-cache middleware: answer unchanged repeat ``read_file`` calls."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from langchain.agents.middleware import AgentMiddleware, ToolCallRequest
from langchain_core.messages import ToolMessage

from workspace import MAX_DIFF_INPUT_CHARS, stat_fingerprint

from .paths import _LocalPathMixin, _same_path, _validate
from .results import (
    _has_media_message,
    _map_result_messages,
    _result_is_success,
    _result_messages,
)

# Read cache skips files larger than this: caching a huge file is not worth the
# state size, and the read result itself is already expensive.
MAX_CACHED_FILE_BYTES = MAX_DIFF_INPUT_CHARS

# A LocalShellBackend read mirrors these deepagents defaults; the cache key
# includes them so two reads with different windows never collide.
DEFAULT_READ_OFFSET = 0
DEFAULT_READ_LIMIT = 1000

READ_ANNOTATION_KEY = "stigmergy_read"

# Markers deepagents adds when a read is not the whole requested file: tool-side
# size truncation, a long line cut mid-way, overflow clipping of an old result,
# or a head/tail preview replacing an evicted one. A result carrying any marker
# must never satisfy the read cache, because the conversation lacks full content.
_TRUNCATED_READ_MARKERS = (
    "Output was truncated due to size limits",
    "truncated due to size",
    "truncated mid-line",
    "Output was truncated due to context window size limits",
    "lines truncated] ...",
    "Tool result too large",
    "chars clipped",
)


def _read_window(args: Mapping[str, Any]) -> tuple[int, int] | None:
    offset = args.get("offset", DEFAULT_READ_OFFSET)
    limit = args.get("limit", DEFAULT_READ_LIMIT)
    if offset is None:
        offset = DEFAULT_READ_OFFSET
    if limit is None:
        limit = DEFAULT_READ_LIMIT
    if isinstance(offset, bool) or not isinstance(offset, int):
        return None
    if isinstance(limit, bool) or not isinstance(limit, int):
        return None
    return offset, limit


def _annotation(message: ToolMessage) -> dict[str, Any] | None:
    annotation = message.additional_kwargs.get(READ_ANNOTATION_KEY)
    return annotation if isinstance(annotation, dict) else None


def _message_text(message: ToolMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    blocks = getattr(message, "content_blocks", None) or []
    texts = []
    for block in blocks:
        if (
            isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        ):
            texts.append(block["text"])
    return "\n".join(texts)


def _has_truncation_notice(message: ToolMessage) -> bool:
    text = _message_text(message)
    return any(marker in text for marker in _TRUNCATED_READ_MARKERS)


def _find_previous_read(
    state: Any, path: str, offset: int, limit: int
) -> ToolMessage | None:
    messages = state.get("messages", []) if isinstance(state, Mapping) else []
    if not isinstance(messages, list):
        return None
    for message in reversed(messages):
        if not isinstance(message, ToolMessage):
            continue
        annotation = _annotation(message)
        if annotation is None:
            continue
        if message.status == "error":
            continue
        if not _same_path(annotation.get("path"), path):
            continue
        if annotation.get("offset") != offset or annotation.get("limit") != limit:
            continue
        if not isinstance(message.content, str) or not message.content:
            continue
        # Overflow clipping rewrites content in place while preserving
        # additional_kwargs, so the annotation alone cannot prove the full
        # result still lives in the conversation.
        if _has_truncation_notice(message):
            continue
        return message
    return None


def _previous_stat(message: ToolMessage) -> tuple[int, int] | None:
    annotation = _annotation(message)
    if annotation is None:
        return None
    stat = annotation.get("stat")
    if (
        isinstance(stat, (list, tuple))
        and len(stat) == 2
        and all(isinstance(part, int) for part in stat)
    ):
        return (stat[0], stat[1])
    return None


def _annotate(message: ToolMessage, annotation: dict[str, Any]) -> ToolMessage:
    return message.model_copy(
        update={
            "additional_kwargs": {
                **message.additional_kwargs,
                READ_ANNOTATION_KEY: annotation,
            }
        }
    )


def _prepend_notice(message: ToolMessage, notice: str) -> ToolMessage:
    if not isinstance(message.content, str):
        return message
    return message.model_copy(update={"content": notice + message.content})


class ReadCacheMiddleware(_LocalPathMixin, AgentMiddleware):
    """Answer unchanged repeat ``read_file`` calls from the previous result."""

    def wrap_tool_call(self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], Any]) -> Any:
        if request.tool_call.get("name") != "read_file":
            return handler(request)
        args = request.tool_call.get("args") or {}
        if not isinstance(args, Mapping):
            return handler(request)
        path = _validate(args.get("file_path"))
        if path is None:
            return handler(request)
        window = _read_window(args)
        if window is None:
            return handler(request)
        offset, limit = window
        local = self._local_path(path)
        if local is None:
            return handler(request)

        current_stat = stat_fingerprint(local)
        previous = _find_previous_read(request.state, path, offset, limit)
        changed = False
        if previous is not None and current_stat is not None:
            if _previous_stat(previous) == current_stat:
                return ToolMessage(
                    content=(
                        f"Already read {path} (offset={offset}, limit={limit}) and "
                        "the file is unchanged since that read; its content is "
                        "already in this conversation, so it was not read again."
                    ),
                    name="read_file",
                    tool_call_id=str(request.tool_call.get("id", "")),
                    status="success",
                )
            changed = True

        result = handler(request)
        if not _result_is_success(result):
            return result
        if _has_media_message(result):
            return result

        if changed:
            result = _map_result_messages(
                result,
                lambda message: _prepend_notice(
                    message,
                    "Note: this file changed since the previous read; showing "
                    "the current content.\n\n",
                ),
            )
        # A truncated or clipped read is not the full range; do not annotate it
        # as cacheable, or a repeat would receive a stub instead of the rest.
        if any(
            _has_truncation_notice(message) for message in _result_messages(result)
        ):
            return result
        if current_stat is None or current_stat[0] > MAX_CACHED_FILE_BYTES:
            return result
        return _map_result_messages(
            result,
            lambda message: _annotate(
                message,
                {
                    "path": path,
                    "offset": offset,
                    "limit": limit,
                    "stat": current_stat,
                },
            ),
        )
