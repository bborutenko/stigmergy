"""The tools the Judger agent calls to inspect one run and check its verdict.

Each tool is a thin JSON wrapper around a ``JudgerSession`` method: it parses
model-provided strings, delegates the decision to the session, and returns a
JSON string. A tool never raises into the agent loop — a bad artifact name, a
missing file, an unparsable verdict or an unexpected failure all come back as
``{"ok": false, ...}``.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from langchain.tools import tool
from langchain_core.tools import BaseTool
from pydantic import ValidationError

from config.logging import get_logger
from contracts import Verdict

from .session import JudgerSession

logger = get_logger(__name__)


def build_tools(session: JudgerSession) -> list[BaseTool]:
    """Build the tool list bound to ``session``, in the order the model sees them."""

    @tool
    def read_plan() -> str:
        """Return the plan this run was supposed to execute, as JSON.

        Call this first. It returns the whole ``Plan``: the overall description,
        every task with its id, description, relevant files and tools, and the
        execution sequence. Judge every task in it, and judge no other task.
        """
        return _guard("read_plan", session.read_plan)

    @tool
    def list_artifacts() -> str:
        """List the files this attempt left in its artifact directory, as JSON.

        The result has ``directory`` and ``files``: bare file names, sorted.
        Pass one of them to ``read_artifact`` to read its content. Typical
        names are ``plan.json``, ``graph.py``, ``checks.json``, ``manifest.json``
        and ``build_failure.json``, but list the directory instead of assuming.
        """
        return _guard("list_artifacts", session.list_artifacts)

    @tool
    def read_artifact(name: str) -> str:
        """Read one artifact file from this attempt, as JSON.

        ``name`` is a bare file name from ``list_artifacts``; absolute paths,
        path separators and ``..`` are rejected. Returns ``content``,
        ``truncated`` and ``total_chars``. Content over 20000 characters is
        truncated, so read the plan and the files that matter first. A missing
        file returns ``{"ok": false, "error": "artifact_not_found"}`` with the
        available names.

        An artifact states what the run claims. It is not evidence until you
        have verified the claim against the real project files.
        """
        return _guard("read_artifact", lambda: session.read_artifact(name))

    @tool
    def check_coverage(verdict_json: str) -> str:
        """Check that a verdict covers every plan task exactly once.

        Pass the verdict as a JSON string. Returns ``ok``, ``complete`` and
        ``errors``: an empty ``errors`` list means every plan task id appears in
        ``per_task`` and no verdict names an unknown task. Run this on your
        draft verdict before returning it, and fix every error it reports. An
        unparsable verdict returns ``{"ok": false, "error": "invalid_verdict"}``
        with the validation message.
        """
        return _guard(
            "check_coverage", lambda: _checked_coverage(session, verdict_json)
        )

    return [read_plan, list_artifacts, read_artifact, check_coverage]


def _checked_coverage(session: JudgerSession, verdict_json: str) -> str:
    try:
        verdict = Verdict.model_validate_json(verdict_json)
    except ValidationError as error:
        return _error("invalid_verdict", str(error))

    errors = session.coverage_errors(verdict)
    return json.dumps(
        {"ok": True, "complete": not errors, "errors": errors},
        indent=2,
        ensure_ascii=False,
    )


def _guard(name: str, call: Callable[[], str]) -> str:
    try:
        return call()
    except Exception as error:  # noqa: BLE001 - logged with context, returned as JSON
        # The agent loop must never see an exception. Unexpected failures are a
        # bug, so they are logged with a stack trace for the developer but
        # returned to the model as a plain error object.
        logger.exception("judger tool %s failed", name)
        return _error("internal_error", f"{type(error).__name__}: {error}")


def _error(code: str, detail: str, **extra: object) -> str:
    return json.dumps({"ok": False, "error": code, "detail": detail, **extra})
