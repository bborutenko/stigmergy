"""One build attempt: the state machine the Builder agent drives through tools.

A session owns exactly one attempt. The model writes a source, the session runs
the check ladder against it, and the model repairs it until the dry run passes
or the repair budget is spent. This module is the only place that decides what
"accepted", "exhausted" and "no progress" mean; the tools in ``tools.py`` are a
thin JSON wrapper around it.

The session never calls a model. The dry run always uses ``FakeNodeFactory``
with a script derived from the authored manifest's own routes, so a check is
deterministic and offline.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from contracts import (
    BuildFailure,
    CheckResult,
    Diagnostic,
    FailureReason,
    GraphManifest,
    Plan,
    RouteManifest,
    Rung,
)
from graph.dynamic import FakeNodeFactory, run_ladder
from storage import Store
from workflow import END
from workflow.errors import ErrorCode

# The compile preview only needs a limit so the ladder has a value; nothing is
# invoked. The real dry run uses the manifest's own run budget instead.
_PREVIEW_RECURSION_LIMIT = 1_000


class SessionStateError(Exception):
    """A session method was called before the state it requires exists."""


@dataclass(frozen=True)
class _Draft:
    """One written source and its identity."""

    source: str
    sha256: str


class BuildSession:
    """The state of one attempt, from the first write to acceptance or failure."""

    def __init__(
        self,
        *,
        plan: Plan,
        run_id: str,
        attempt: int,
        store: Store,
        workspace: Path,
        max_repairs: int,
        timeout_s: float,
    ) -> None:
        """Capture the identity and budget of one attempt.

        ``plan`` is the plan the model is building for; ``run_id`` and
        ``attempt`` identify the attempt; ``store`` is where plans, sources,
        checks, manifests and failures are recorded; ``workspace`` is the
        ephemeral scratch directory the check ladder runs against;
        ``max_repairs`` caps how many repair writes follow the first draft;
        ``timeout_s`` bounds each check ladder run. These attributes are
        read-only by convention: treat them as fixed for the life of the
        session and do not reassign them. ``failure`` is the ``BuildFailure``
        that ``fail()`` recorded, or ``None`` while the attempt has not
        reported one.
        """
        self.plan = plan
        self.run_id = run_id
        self.attempt = attempt
        self.store = store
        self.workspace = workspace
        self.max_repairs = max_repairs
        self.timeout_s = timeout_s

        self._writes = 0
        self._current: _Draft | None = None
        self._accepted = False
        self._results: list[tuple[str, CheckResult]] = []
        self._checks: dict[tuple[str, Rung], CheckResult] = {}
        self._last_by_rung: dict[Rung, CheckResult] = {}
        self._manifest: GraphManifest | None = None
        self._failure: BuildFailure | None = None

    # ----- identity -----

    @property
    def accepted(self) -> bool:
        """True once ``accept()`` has produced an accepted graph."""
        return self._accepted

    @property
    def repairs(self) -> int:
        """How many repairs have been written so far (0 before the first draft)."""
        return max(0, self._writes - 1)

    @property
    def has_source(self) -> bool:
        """True once at least one source has been written."""
        return self._current is not None

    @property
    def no_progress(self) -> bool:
        """True when the last three failing checks share rung and first code."""
        failures = [result for _, result in self._results if not result.ok]
        if len(failures) < 3:
            return False
        keys = {_failure_key(result) for result in failures[-3:]}
        return len(keys) == 1

    @property
    def failure(self) -> BuildFailure | None:
        """The failure ``fail()`` recorded, or ``None`` while none was reported."""
        return self._failure

    # ----- model-facing operations -----

    def read_plan(self) -> str:
        """Return the plan as pretty JSON."""
        return self.plan.model_dump_json(indent=2)

    def write_graph(self, source: str) -> str:
        """Store a draft or repair and return a JSON receipt.

        The first write is the initial draft; every later write is a repair. A
        write is refused after acceptance, and once ``max_repairs`` repairs have
        been written the refusal records a ``repairs_exhausted`` failure.
        """
        if self._accepted:
            return _json(
                {
                    "ok": False,
                    "error": "already_accepted",
                    "detail": "the graph has been accepted; no further writes are allowed",
                }
            )

        if self._writes >= 1 + self.max_repairs:
            failure = self.fail("repairs_exhausted")
            return _json(
                {
                    "ok": False,
                    "error": "repairs_exhausted",
                    "detail": (
                        f"the attempt has used {self.repairs} of {self.max_repairs} "
                        "repairs; report the failure instead of writing again"
                    ),
                    "failure": failure.model_dump(mode="json"),
                }
            )

        draft = _Draft(source=source, sha256=_sha256(source))
        first_write = self._writes == 0
        self._writes += 1
        self._current = draft

        if first_write:
            self.store.save_plan(self.run_id, self.attempt, self.plan)
        self.store.save_source(self.run_id, self.attempt, source)

        return _json(
            {
                "ok": True,
                "sha256": draft.sha256,
                "bytes": len(source.encode("utf-8")),
                "repairs_left": max(0, self.max_repairs - self.repairs),
            }
        )

    def check(self, rung: Rung) -> CheckResult:
        """Run the ladder up to ``rung`` against the current source.

        Results are memoized on ``(source sha256, requested rung)``: checking an
        unchanged source again returns the stored result without touching the
        sandbox.
        """
        draft = self._require_source("check")
        key = (draft.sha256, rung)
        cached = self._checks.get(key)
        if cached is not None:
            return cached

        result = self._run(rung, draft)
        self._checks[key] = result
        self._results.append((draft.sha256, result))
        self._last_by_rung[rung] = result
        if result.rung != rung:
            self._last_by_rung[result.rung] = result
        if result.manifest is not None:
            self._manifest = result.manifest
        return result

    def diagnostics(self, rung: Rung) -> CheckResult:
        """Return the last result for ``rung``, or a failed "not checked" result."""
        stored = self._last_by_rung.get(rung)
        if stored is not None:
            return stored
        return CheckResult(
            rung=rung,
            ok=False,
            diagnostics=[
                Diagnostic(
                    code=str(ErrorCode.E_NOT_CHECKED),
                    message=f"the {rung.value} rung has not run yet",
                    path="graph.py",
                )
            ],
        )

    def summarize(self) -> str:
        """Return a JSON view of the last compiled manifest, or an error object."""
        manifest = self._manifest
        if manifest is None:
            return _json(
                {
                    "ok": False,
                    "error": "no_manifest",
                    "detail": (
                        "no manifest has been compiled yet; run check_graph"
                    ),
                }
            )

        covered = {node.task_id for node in manifest.nodes}
        uncovered = sorted(
            task.id for task in self.plan.tasks if task.id not in covered
        )
        return _json(
            {
                "ok": True,
                "entry": manifest.entry,
                "nodes": [
                    {
                        "id": node.id,
                        "task_id": node.task_id,
                        "skills": node.skills,
                        "budget": node.budget.model_dump(mode="json"),
                    }
                    for node in manifest.nodes
                ],
                "routes": [
                    {
                        "src": route.src,
                        "targets": route.targets,
                        "max_iterations": route.max_iterations,
                        "on_exhausted": route.on_exhausted,
                    }
                    for route in manifest.routes
                ],
                "uncovered_tasks": uncovered,
            }
        )

    def accept(self) -> str:
        """Persist the accepted artifacts for a source whose dry run passed."""
        if self._accepted:
            return _json(
                {
                    "ok": False,
                    "error": "already_accepted",
                    "detail": "this attempt has already been accepted",
                }
            )

        draft = self._require_source("accept")
        dry_run = self._checks.get((draft.sha256, Rung.DRY_RUN))
        if dry_run is None or not dry_run.ok or dry_run.rung != Rung.DRY_RUN:
            return _json(
                {
                    "ok": False,
                    "error": "dry_run_not_passed",
                    "detail": (
                        "the current source has no passing dry_run check; call "
                        'check_graph("dry_run") and fix the diagnostics first'
                    ),
                    "sha256": draft.sha256,
                }
            )
        if dry_run.manifest is None:
            raise SessionStateError("the dry run passed without a manifest")

        manifest = dry_run.manifest
        manifest_sha256 = _sha256(manifest.model_dump_json())
        self.store.save_source(self.run_id, self.attempt, draft.source)
        self.store.save_manifest(self.run_id, self.attempt, manifest)
        self.store.save_checks(
            self.run_id, self.attempt, [result for _, result in self._results]
        )
        self._accepted = True

        return _json(
            {
                "ok": True,
                "graph_id": (
                    f"{self.run_id}:attempt{self.attempt}:"
                    f"{manifest_sha256[:12]}"
                ),
                "manifest_sha256": manifest_sha256,
            }
        )

    def fail(self, reason: FailureReason) -> BuildFailure:
        """Record why this attempt stopped, using the last check of the source."""
        draft = self._require_source("fail")
        last = self._last_result(draft.sha256)
        if last is None:
            # The failure needs at least one rung, and the source rung is the
            # cheapest total check. It is not a failure of the source itself.
            last = self.check(Rung.SOURCE)

        failure = BuildFailure(
            reason=reason,
            attempt=self.attempt,
            repairs=self.repairs,
            source_sha256=draft.sha256,
            rung=last.rung,
            codes=[diagnostic.code for diagnostic in last.diagnostics],
            detail=_detail(last),
        )
        self.store.save_failure(self.run_id, self.attempt, failure)
        self.store.save_checks(
            self.run_id, self.attempt, [result for _, result in self._results]
        )
        self._failure = failure
        return failure

    # ----- internals -----

    def _require_source(self, operation: str) -> _Draft:
        if self._current is None:
            raise SessionStateError(
                f"{operation} needs a written source; call write_graph first"
            )
        return self._current

    def _last_result(self, sha256: str) -> CheckResult | None:
        for result_sha, result in reversed(self._results):
            if result_sha == sha256:
                return result
        return None

    def _run(self, rung: Rung, draft: _Draft) -> CheckResult:
        workspace = self._workspace()

        if rung != Rung.DRY_RUN:
            return run_ladder(
                source=draft.source,
                plan=self.plan,
                workspace=workspace,
                rung=rung,
                timeout_s=self.timeout_s,
                factory=FakeNodeFactory({}),
                recursion_limit=_PREVIEW_RECURSION_LIMIT,
            )

        # A dry run needs scripted results, and those depend on the routes of a
        # manifest we do not have yet. Compile first (the factory is not invoked
        # by the compile rung), then script each node from its own route.
        preview = run_ladder(
            source=draft.source,
            plan=self.plan,
            workspace=workspace,
            rung=Rung.COMPILE,
            timeout_s=self.timeout_s,
            factory=FakeNodeFactory({}),
            recursion_limit=_PREVIEW_RECURSION_LIMIT,
        )
        if not preview.ok:
            return preview
        if preview.manifest is None:
            raise SessionStateError("the compile rung passed without a manifest")

        manifest = preview.manifest
        factory = FakeNodeFactory(_dry_run_scripts(manifest))
        return run_ladder(
            source=draft.source,
            plan=self.plan,
            workspace=workspace,
            rung=Rung.DRY_RUN,
            timeout_s=self.timeout_s,
            factory=factory,
            recursion_limit=manifest.budget.max_steps,
        )

    def _workspace(self) -> Path:
        return self.workspace


def _dry_run_scripts(manifest: GraphManifest) -> dict[str, list[dict[str, object]]]:
    """One deterministic result per node that walks forward through the graph.

    Each node picks the first non-END target that can still reach END, so the
    dry run visits as much of the graph as one scripted path can. END is chosen
    only when no forward target can reach it.
    """
    routes = {route.src: route for route in manifest.routes}
    scripts: dict[str, list[dict[str, object]]] = {}
    for node in manifest.nodes:
        route = routes[node.id]
        target = _forward_target(route, routes)
        scripts[node.id] = [
            {
                "summary": f"dry run executed {node.id}",
                "next_node": target,
                "reason": "deterministic dry-run routing",
                "problem": None,
            }
        ]
    return scripts


def _forward_target(
    route: RouteManifest, routes: dict[str, RouteManifest]
) -> str:
    """The first target that can still reach END, else END, else the first target."""
    for target in route.targets:
        if target != END and _reaches_end(target, routes):
            return target
    if END in route.targets:
        return END
    return route.targets[0]


def _reaches_end(start: str, routes: dict[str, RouteManifest]) -> bool:
    seen: set[str] = set()
    stack = [start]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        route = routes.get(current)
        if route is None:
            continue
        if END in route.targets or route.on_exhausted == END:
            return True
        for target in (*route.targets, route.on_exhausted):
            if target != END and target not in seen:
                stack.append(target)
    return False


def _failure_key(result: CheckResult) -> tuple[Rung, str]:
    first = result.diagnostics[0].code if result.diagnostics else ""
    return result.rung, first


def _detail(result: CheckResult) -> str:
    messages = [diagnostic.message for diagnostic in result.diagnostics]
    if messages:
        return "; ".join(messages)
    if result.ok:
        return f"the last check ({result.rung.value}) passed"
    return f"the {result.rung.value} rung failed without a diagnostic"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _json(payload: object) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False)
