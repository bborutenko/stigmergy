"""The middleware stack every workspace-reading agent shares."""

from __future__ import annotations

from langchain.agents.middleware import AgentMiddleware, TodoListMiddleware

from .changes import ChangeMiddleware
from .read_cache import ReadCacheMiddleware


def workspace_middlewares() -> list[AgentMiddleware]:
    return [TodoListMiddleware(), ReadCacheMiddleware(), ChangeMiddleware()]
