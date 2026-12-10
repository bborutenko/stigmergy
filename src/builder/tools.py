"""The tools the Builder agent calls to author one graph.

Every tool is a thin JSON wrapper around a ``BuildSession`` method: it parses
model-provided strings, delegates the decision to the session, and returns a
JSON string. A tool never raises into the agent loop — a bad rung, a call made
too early, or an unexpected failure all come back as ``{"ok": false, ...}``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import get_args

from langchain.tools import tool
from langchain_core.tools import BaseTool

from config.logging import get_logger
from contracts import FailureReason, Rung

from .session import BuildSession, SessionStateError

logger = get_logger(__name__)


def build_tools(session: BuildSession) -> list[BaseTool]:
    """Build the tool list bound to ``session``, in the order the model sees them."""

    @tool
    def read_plan() -> str:
        """Return the plan this build attempt must implement, as JSON.

        Call this first. It returns the whole ``Plan`` object: the overall
        description, every task with its id, description, relevant files and
        tools, and the execution sequence. Every node you declare must claim
        one of these task ids.
        """
        return _guard("read_plan", session.read_plan)

    @tool
    def write_graph(source: str) -> str:
        """Store the complete source of ``graph.py`` for the current attempt.

        Call this with the whole file, not a fragment. The first call is the
        initial draft; every later call replaces it and spends one repair. Do
        not use the built-in write_file/edit_file tools for the graph: this tool
        is what records the artifact and tracks the repair budget.

        Returns JSON with ``ok``, ``sha256``, ``bytes`` and ``repairs_left``.
        When the repair budget is exhausted it returns
        ``{"ok": false, "error": "repairs_exhausted"}`` and records a failure;
        do not call it again in that case.
        """
        return _guard("write_graph", lambda: session.write_graph(source))

    @tool
    def check_graph(rung: str) -> str:
        """Run the verification ladder against the current source, up to ``rung``.

        Valid rungs, cheapest first: ``"source"`` (parse, imports, entrypoint),
        ``"author"`` (execute in the sandbox and get a manifest),
        ``"structure"`` (validate the manifest), ``"compile"`` (build the
        LangGraph), ``"dry_run"`` (execute it with scripted results). The ladder
        stops at the first failing rung.

        Call ``check_graph("dry_run")`` after writing, then fix every diagnostic
        and write again. When the dry run passes, call ``accept_graph``. Checking
        an unchanged source again returns the stored result without re-running
        the sandbox. Returns the ``CheckResult`` as JSON.
        """
        parsed = _parse_rung(rung)
        if not isinstance(parsed, Rung):
            return parsed
        return _guard("check_graph", lambda: session.check(parsed).model_dump_json())

    @tool
    def show_diagnostics(rung: str) -> str:
        """Return the last stored result for one rung, as JSON.

        Use this to re-read the diagnostics of a rung you already ran without
        paying for the check again. If that rung has not run yet, the result has
        ``ok: false`` and the code ``E_NOT_CHECKED``; call ``check_graph`` for
        that rung instead. Valid rung names are the same as ``check_graph``.
        """
        parsed = _parse_rung(rung)
        if not isinstance(parsed, Rung):
            return parsed
        return _guard(
            "show_diagnostics", lambda: session.diagnostics(parsed).model_dump_json()
        )

    @tool
    def summarize_manifest() -> str:
        """Summarise the last compiled manifest, as JSON.

        Returns ``entry``, every node with its ``task_id``, ``skills`` and
        ``budget``, every route with its targets and retry cap, and
        ``uncovered_tasks`` (plan tasks no node claims). Use it to confirm that
        the graph you wrote matches the plan before accepting. If nothing has
        compiled yet it returns ``{"ok": false, "error": "no_manifest"}``.
        """
        return _guard("summarize_manifest", session.summarize)

    @tool
    def accept_graph() -> str:
        """Accept the current graph and persist the attempt's artifacts.

        Call this only after ``check_graph("dry_run")`` passed on the current
        source. It saves the source, the manifest and every check result, and
        returns JSON with ``ok``, ``graph_id``, ``manifest_sha256`` and ``path``.
        After acceptance no further ``write_graph`` calls are allowed; do not
        keep polishing.
        """
        return _guard("accept_graph", session.accept)

    @tool
    def report_build_failure(reason: str) -> str:
        """Stop the attempt and record why it could not produce a graph.

        Call this instead of looping when the same error repeats three times or
        the repairs run out. ``reason`` must be one of ``"repairs_exhausted"``,
        ``"no_progress"`` or ``"not_accepted"``. Returns the recorded
        ``BuildFailure`` as JSON.
        """
        valid = get_args(FailureReason)
        if reason not in valid:
            return _error(
                "invalid_reason",
                f"reason {reason!r} is not one of {list(valid)}",
            )
        return _guard("report_build_failure", lambda: session.fail(reason).model_dump_json())

    return [
        read_plan,
        write_graph,
        check_graph,
        show_diagnostics,
        summarize_manifest,
        accept_graph,
        report_build_failure,
    ]


def _parse_rung(value: str) -> Rung | str:
    """Return a ``Rung``, or an error JSON string listing the valid rungs."""
    try:
        return Rung(value)
    except ValueError:
        valid = [rung.value for rung in Rung]
        return _error(
            "invalid_rung",
            f"rung {value!r} is not one of {valid}",
            valid_rungs=valid,
        )


def _guard(name: str, call: Callable[[], str]) -> str:
    try:
        return call()
    except SessionStateError as error:
        return _error("invalid_state", str(error))
    except Exception as error:  # noqa: BLE001 - logged with context, returned as JSON
        # The agent loop must never see an exception. Unexpected failures are a
        # bug, so they are logged with a stack trace for the developer but
        # returned to the model as a plain error object.
        logger.exception("builder tool %s failed", name)
        return _error("internal_error", f"{type(error).__name__}: {error}")


def _error(code: str, detail: str, **extra: object) -> str:
    return json.dumps({"ok": False, "error": code, "detail": detail, **extra})
