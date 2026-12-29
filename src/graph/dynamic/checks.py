"""The verification ladder: five rungs from authored source to a dry run.

Each rung returns the same ``CheckResult`` and stops the ladder on its first
failure, so the caller shows one problem at a time instead of a wall of
diagnostics from checks that no longer apply. Every rung is total over the input
it is meant to reject: a bad source or a bad manifest is a diagnostic, not an
exception. Exceptions from outside the authored artifact (a broken factory, a
bug in the compiler) are deliberately not swallowed.
"""

from __future__ import annotations

import ast
import time
from pathlib import Path

from langgraph.errors import GraphRecursionError

from contracts import CheckResult, Diagnostic, GraphManifest, Plan, Rung
from sandbox import run_authoring
from workflow import validate_manifest
from workflow.errors import ErrorCode

from .compiler import RoutingError, compile_manifest, initial_state
from .nodes import NodeFactory

MAX_SOURCE_CHARS = 100_000

# Modules an authored file may import. `workflow` is the authoring library and
# `contracts` holds the shared pydantic types it re-exports; the rest are the
# standard library the documented examples use.
ALLOWED_MODULES: frozenset[str] = frozenset(
    {"workflow", "contracts", "typing", "dataclasses", "collections", "itertools", "json"}
)

_ENTRYPOINT = "build_workflow"
_GRAPH_LABEL = "graph.py"
_MESSAGE_LIMIT = 300


def check_source(source: str) -> CheckResult:
    """Rung 1: parse the source and check its imports and entrypoint."""
    started = time.monotonic()
    diagnostics = _source_diagnostics(source)
    return CheckResult(
        rung=Rung.SOURCE,
        ok=not diagnostics,
        diagnostics=diagnostics,
        duration_ms=_elapsed_ms(started),
    )


def check_authoring(
    *,
    source: str,
    plan: Plan,
    workspace: Path,
    timeout_s: float,
) -> CheckResult:
    """Rung 2: run the source in the sandbox and take the manifest it builds."""
    started = time.monotonic()
    result = run_authoring(
        source=source, plan=plan, workspace=workspace, timeout_s=timeout_s
    )
    return CheckResult(
        rung=Rung.AUTHOR,
        ok=result.ok,
        diagnostics=[] if result.ok else result.diagnostics,
        manifest=result.manifest if result.ok else None,
        duration_ms=_elapsed_ms(started),
    )


def check_structure(manifest: GraphManifest, plan: Plan) -> CheckResult:
    """Rung 3: run the structural validator over the authored manifest."""
    started = time.monotonic()
    diagnostics = validate_manifest(manifest, plan)
    ok = not diagnostics
    return CheckResult(
        rung=Rung.STRUCTURE,
        ok=ok,
        diagnostics=diagnostics,
        manifest=manifest if ok else None,
        duration_ms=_elapsed_ms(started),
    )


def check_compile(
    manifest: GraphManifest,
    plan: Plan,
    factory: NodeFactory,
    *,
    recursion_limit: int,
) -> CheckResult:
    """Rung 4: build the LangGraph, without invoking a node."""
    started = time.monotonic()
    try:
        compile_manifest(
            manifest, plan, factory, recursion_limit=recursion_limit
        )
    except Exception as error:  # noqa: BLE001 - reported as E_COMPILE, not swallowed
        return CheckResult(
            rung=Rung.COMPILE,
            ok=False,
            diagnostics=[
                _diagnostic(
                    ErrorCode.E_COMPILE,
                    f"the manifest does not compile: {type(error).__name__}: {error}",
                    node_id=getattr(error, "node_id", None),
                )
            ],
            duration_ms=_elapsed_ms(started),
        )
    return CheckResult(
        rung=Rung.COMPILE,
        ok=True,
        manifest=manifest,
        duration_ms=_elapsed_ms(started),
    )


def check_dry_run(
    manifest: GraphManifest,
    plan: Plan,
    factory: NodeFactory,
    *,
    max_steps: int,
) -> CheckResult:
    """Rung 5: execute the graph against the factory until it stops or runs out."""
    started = time.monotonic()
    try:
        compiled = compile_manifest(
            manifest, plan, factory, recursion_limit=max_steps
        )
        state = compiled.invoke(initial_state())
    except RoutingError as error:
        return CheckResult(
            rung=Rung.DRY_RUN,
            ok=False,
            diagnostics=[
                _diagnostic(
                    ErrorCode.E_ROUTING,
                    str(error),
                    node_id=error.node_id,
                )
            ],
            duration_ms=_elapsed_ms(started),
        )
    except GraphRecursionError as error:
        return CheckResult(
            rung=Rung.DRY_RUN,
            ok=False,
            diagnostics=[
                _diagnostic(
                    ErrorCode.E_RECURSION,
                    f"the dry run exceeded {max_steps} steps: {error}",
                )
            ],
            duration_ms=_elapsed_ms(started),
        )

    return CheckResult(
        rung=Rung.DRY_RUN,
        ok=True,
        manifest=manifest,
        trace=list(state.get("trace", [])),
        duration_ms=_elapsed_ms(started),
    )


def run_ladder(
    *,
    source: str,
    plan: Plan,
    workspace: Path,
    rung: Rung,
    timeout_s: float,
    factory: NodeFactory,
    recursion_limit: int,
) -> CheckResult:
    """Run the rungs in order, stopping at ``rung`` or at the first failure.

    The manifest that the authoring rung produced is threaded through the later
    rungs, so the compiler never re-parses or re-validates the source.
    """
    result = check_source(source)
    if not result.ok or rung == Rung.SOURCE:
        return result

    result = check_authoring(
        source=source, plan=plan, workspace=workspace, timeout_s=timeout_s
    )
    if not result.ok or rung == Rung.AUTHOR:
        return result
    if result.manifest is None:
        raise RuntimeError("the authoring rung reported success without a manifest")
    manifest = result.manifest

    result = check_structure(manifest, plan)
    if not result.ok or rung == Rung.STRUCTURE:
        return result

    result = check_compile(
        manifest, plan, factory, recursion_limit=recursion_limit
    )
    if not result.ok or rung == Rung.COMPILE:
        return result

    return check_dry_run(manifest, plan, factory, max_steps=recursion_limit)


def _source_diagnostics(source: str) -> list[Diagnostic]:
    if len(source) > MAX_SOURCE_CHARS:
        return [
            _diagnostic(
                ErrorCode.E_SOURCE_TOO_LARGE,
                f"source is {len(source)} characters; the limit is {MAX_SOURCE_CHARS}",
            )
        ]

    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        return [
            _diagnostic(
                ErrorCode.E_SYNTAX,
                f"syntax error: {error.msg}",
                line=error.lineno,
            )
        ]
    except ValueError as error:
        return [_diagnostic(ErrorCode.E_SYNTAX, f"source cannot be parsed: {error}")]

    diagnostics: list[Diagnostic] = []
    for node in sorted(
        (node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))),
        key=lambda node: (node.lineno, node.col_offset),
    ):
        diagnostics.extend(_import_diagnostics(node))

    if not _defines_entrypoint(tree):
        diagnostics.append(
            _diagnostic(
                ErrorCode.E_ENTRYPOINT,
                f"{_GRAPH_LABEL} must define a function named {_ENTRYPOINT}(plan)",
            )
        )
    return diagnostics


def _import_diagnostics(node: ast.Import | ast.ImportFrom) -> list[Diagnostic]:
    if isinstance(node, ast.Import):
        modules = [alias.name for alias in node.names]
    elif node.module is not None:
        modules = [node.module]
    else:
        modules = ["." * node.level or "."]

    diagnostics: list[Diagnostic] = []
    for module in modules:
        if module.split(".")[0] in ALLOWED_MODULES:
            continue
        diagnostics.append(
            _diagnostic(
                ErrorCode.E_IMPORT_DENIED,
                f"importing {module!r} is not allowed; allowed modules: "
                f"{', '.join(sorted(ALLOWED_MODULES))}",
                line=node.lineno,
            )
        )
    return diagnostics


def _defines_entrypoint(tree: ast.Module) -> bool:
    return any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == _ENTRYPOINT
        for node in tree.body
    )


def _diagnostic(
    code: ErrorCode,
    message: str,
    *,
    line: int | None = None,
    node_id: str | None = None,
    task_id: str | None = None,
) -> Diagnostic:
    if len(message) > _MESSAGE_LIMIT:
        message = message[: _MESSAGE_LIMIT - 1] + "…"
    return Diagnostic(
        code=str(code),
        message=message,
        path=_GRAPH_LABEL,
        line=line,
        node_id=node_id,
        task_id=task_id,
    )


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
