"""Shared ToolMessage/Command result helpers for the workspace middlewares."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from langchain_core.messages import ToolMessage
from langgraph.types import Command


def _result_messages(result: Any) -> list[ToolMessage]:
    if isinstance(result, ToolMessage):
        return [result]
    if isinstance(result, Command) and isinstance(result.update, Mapping):
        messages = result.update.get("messages")
        if isinstance(messages, ToolMessage):
            return [messages]
        if isinstance(messages, list):
            return [message for message in messages if isinstance(message, ToolMessage)]
    return []


def _result_is_success(result: Any) -> bool:
    messages = _result_messages(result)
    if not messages:
        return isinstance(result, Command)
    return all(message.status != "error" for message in messages)


def _has_media_message(result: Any) -> bool:
    for message in _result_messages(result):
        if message.additional_kwargs.get("read_file_media_type"):
            return True
        if not isinstance(message.content, str):
            return True
        blocks = getattr(message, "content_blocks", None) or []
        if any(
            isinstance(block, dict) and block.get("type") not in (None, "text")
            for block in blocks
        ):
            return True
    return False


def _map_result_messages(
    result: Any, transform: Callable[[ToolMessage], ToolMessage]
) -> Any:
    """Apply ``transform`` to every ToolMessage carried by a tool result.

    A plain ToolMessage stays a ToolMessage; a Command keeps its other update
    keys, goto, resume and graph fields.
    """
    if isinstance(result, ToolMessage):
        return transform(result)
    if not isinstance(result, Command):
        return result
    update = result.update
    if not isinstance(update, Mapping) or "messages" not in update:
        return result
    messages = update["messages"]
    changed = False
    if isinstance(messages, ToolMessage):
        new_message = transform(messages)
        if new_message is not messages:
            changed = True
            messages = new_message
            return replace(result, update={**update, "messages": messages})
        return result
    if isinstance(messages, list):
        new_messages: list[Any] = []
        for message in messages:
            if isinstance(message, ToolMessage):
                new_message = transform(message)
                if new_message is not message:
                    changed = True
                new_messages.append(new_message)
            else:
                new_messages.append(message)
        if changed:
            return replace(result, update={**update, "messages": new_messages})
    return result
