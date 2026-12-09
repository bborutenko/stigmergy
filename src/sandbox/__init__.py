"""One isolated child process per authoring attempt.

Public API::

    from sandbox import AuthoringResult, run_authoring

Importing this package pulls in ``pydantic``, ``contracts`` and the error codes
only — not ``langchain``, ``langgraph``, ``deepagents`` or ``settings`` — so the
parent can run the sandbox without an API key or a framework import.
"""

from __future__ import annotations

from .runner import AuthoringResult, run_authoring

__all__ = ["AuthoringResult", "run_authoring"]
