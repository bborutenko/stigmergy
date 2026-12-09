"""Trusted entrypoint that runs authored ``graph.py`` in a child interpreter.

Usage::

    python -I launcher.py <graph.py> <plan.json> <result.json>

The launcher, never the generated file, is the parent's argv. The child runs
isolated (``-I``): no user site-packages and no ``PYTHONPATH``. This file
therefore puts the project's ``src`` root on ``sys.path`` itself, which is the
only reason ``contracts`` and ``workflow`` resolve at all.

The result file always says what happened — ``{"ok": true, "manifest": ...}`` or
``{"ok": false, "diagnostics": [...]}`` — so the parent never has to parse a
traceback out of stderr. Exit status is 0 on success and 1 on failure.

The generated file is loaded with ``importlib`` from an explicit file location,
never with ``runpy.run_path`` and never by putting its directory on ``sys.path``.
A generated file lives in a workspace the parent controls, so a sibling
``workflow.py`` or ``contracts.py`` there must not be able to shadow the real
packages the launcher itself imported.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

_SRC_ROOT = Path(__file__).resolve().parents[1]
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

# Imported after sys.path is fixed: `-I` gives the child no other way to see src/.
from contracts import GraphManifest, Plan  # noqa: E402
from workflow import Workflow, WorkflowError  # noqa: E402
from workflow.errors import ErrorCode  # noqa: E402

_GRAPH_LABEL = "graph.py"


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(
            "usage: launcher.py <graph.py> <plan.json> <result.json>",
            file=sys.stderr,
        )
        return 2

    graph_path = Path(argv[0]).resolve()
    plan_path = Path(argv[1]).resolve()
    result_path = Path(argv[2]).resolve()

    try:
        manifest = _compile(graph_path, plan_path)
    except WorkflowError as error:
        _write_failure(result_path, [error.to_diagnostic().model_dump(mode="json")])
        print(f"{graph_path.name}: {error}", file=sys.stderr)
        return 1
    except Exception as exception:  # noqa: BLE001 - mapped to E_RUNTIME, not swallowed
        diagnostic = {
            "code": ErrorCode.E_RUNTIME.value,
            "message": _runtime_message(exception),
            "path": _GRAPH_LABEL,
            "line": _line_in_graph(exception, graph_path),
            "node_id": None,
            "task_id": None,
        }
        _write_failure(result_path, [diagnostic])
        print(f"{_GRAPH_LABEL}: {diagnostic['message']}", file=sys.stderr)
        return 1

    _write(result_path, {"ok": True, "manifest": manifest.model_dump(mode="json")})
    return 0


def _compile(graph_path: Path, plan_path: Path) -> GraphManifest:
    """Load the plan and the generated file, and compile the manifest."""
    plan = Plan.model_validate_json(plan_path.read_text(encoding="utf-8"))
    namespace = _load_graph(graph_path).__dict__

    build_workflow = namespace.get("build_workflow")
    if not callable(build_workflow):
        raise WorkflowError(
            ErrorCode.E_ENTRYPOINT,
            f"{_GRAPH_LABEL} must define a callable build_workflow(plan)",
            line=_definition_line(graph_path, "build_workflow"),
        )

    workflow = build_workflow(plan)
    if not isinstance(workflow, Workflow):
        raise WorkflowError(
            ErrorCode.E_ENTRYPOINT,
            f"build_workflow(plan) returned {type(workflow).__name__}, not a "
            f"workflow.Workflow",
            line=_definition_line(graph_path, "build_workflow"),
        )
    return workflow.build()


def _load_graph(graph_path: Path) -> types.ModuleType:
    """Execute the generated file as a module without touching ``sys.path``.

    ``spec_from_file_location`` names the module explicitly and executes it from
    that path, so the import system never consults the file's directory. The
    module is deliberately not registered in ``sys.modules``: it is loaded once
    and its namespace is all we need.
    """
    spec = importlib.util.spec_from_file_location("_authored_graph", graph_path)
    if spec is None or spec.loader is None:
        raise WorkflowError(
            ErrorCode.E_RUNTIME,
            f"{_GRAPH_LABEL} could not be loaded from {graph_path}",
        )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _definition_line(graph_path: Path, name: str) -> int | None:
    """1-based line of ``def <name>`` in the generated file, when it can be found."""
    try:
        lines = graph_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for number, text in enumerate(lines, start=1):
        if text.lstrip().startswith(f"def {name}("):
            return number
    return None


def _line_in_graph(exception: BaseException, graph_path: Path) -> int | None:
    """Deepest traceback line that lies inside the generated file, if any."""
    line = None
    tb = exception.__traceback__
    while tb is not None:
        filename = Path(tb.tb_frame.f_code.co_filename)
        try:
            matches = filename.resolve() == graph_path
        except OSError:
            matches = False
        if matches:
            line = tb.tb_lineno
        tb = tb.tb_next
    return line


def _runtime_message(exception: BaseException) -> str:
    message = f"{type(exception).__name__}: {exception}"
    return message[:300]


def _write_failure(result_path: Path, diagnostics: list[dict]) -> None:
    _write(result_path, {"ok": False, "diagnostics": diagnostics})


def _write(result_path: Path, payload: dict) -> None:
    result_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
