"""The Builder: author a graph, run the check ladder, and accept a manifest.

Public API::

    from builder import (
        BuildSession,
        SessionStateError,
        build_tools,
    )

Importing this package pulls in pydantic, the sandbox and the LangChain tool
decorator, but not ``settings`` or ``general.agents``: no API key is required
until the agent factory ``build_builder_agent`` is imported (it is exposed
lazily for that reason).

The dynamic-graph runtime — compiling, routing, prompting, running an accepted
manifest and the verification ladder — lives in ``graph.dynamic``.
"""

from __future__ import annotations

from .prompts import BUILDER_SYSTEM_PROMPT
from .session import BuildSession, SessionStateError
from .tools import build_tools

__all__ = [
    "BUILDER_SYSTEM_PROMPT",
    "BuildSession",
    "SessionStateError",
    "build_builder_agent",
    "build_tools",
]


def __getattr__(name: str) -> object:
    # `agents` reads settings, which needs an API key. Importing it lazily keeps
    # `import builder` usable in a bare interpreter.
    if name == "build_builder_agent":
        from .agents import build_builder_agent

        return build_builder_agent
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
