"""The Judger: validate one run against its plan and emit an evidence-based Verdict.

Public API::

    from judger import JudgerSession, build_tools, build_judger_agent

Importing this package pulls in pydantic, the LangChain tool decorator and
``storage``, but not ``settings`` and not a model: no API key is required until
``build_judger_agent`` is imported, so it is exposed lazily for that reason.
"""

from __future__ import annotations

from .prompts import JUDGER_SYSTEM_PROMPT
from .session import MAX_ARTIFACT_CHARS, JudgerSession
from .tools import build_tools

__all__ = [
    "JUDGER_SYSTEM_PROMPT",
    "MAX_ARTIFACT_CHARS",
    "JudgerSession",
    "build_judger_agent",
    "build_tools",
]


def __getattr__(name: str) -> object:
    # `agents` reads settings, which needs an API key. Importing it lazily keeps
    # `import judger` usable in a bare interpreter.
    if name == "build_judger_agent":
        from .agents import build_judger_agent

        return build_judger_agent
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
