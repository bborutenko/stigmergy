"""The static graph's phase nodes: plan, build, execute, judge, finalize, retry."""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path
from typing import Any

from langgraph.errors import GraphBubbleUp

from builder import BuildSession
from contracts import (
    BuildFailure,
    GraphManifest,
    Plan,
    Rung,
    Verdict,
)
from events import phase, sink
from judger import JudgerSession
from workspace import extract_changes

from ..deps import StaticDeps
from ..dynamic import run_graph
from .log import logger
from .prompts import _build_prompt, _feedback, _judge_prompt, _plan_prompt
from .routing import _context
from .state import StaticState, run_id_of
from .util import _short, _structured


class PlanNode:
    """Turn the goal into a plan, or record why it could not."""

    def __init__(self, deps: StaticDeps) -> None:
        """Bind the node to the planner graph and the store."""
        self.deps = deps

    def __call__(self, state: StaticState) -> dict[str, Any]:
        attempt = state["attempt"]
        run_id = run_id_of(state)
        config = {"configurable": {"thread_id": run_id}}
        # The planner keeps one checkpointed thread per run, and its `changes`
        # field accumulates through operator.add. Remember what was already
        # there so this attempt only carries the records it appended.
        planner_change_count = len(extract_changes(self.deps.planner, config))
        phase("plan", "started", detail=f"attempt {attempt}")
        self.deps.store.start_run(run_id, state["goal"])
        self.deps.store.start_attempt(run_id, attempt)
        new_changes: list[dict[str, Any]] = []
        try:
            plan, new_changes = self._plan(
                state, config, before_change_count=planner_change_count
            )
        except GraphBubbleUp:
            # An interrupt is a pause, not a failure: let the graph stop so a
            # resumed run continues this phase.
            raise
        except Exception as error:  # noqa: BLE001 - recorded, then retried
            new_changes = _changes_since(
                extract_changes(self.deps.planner, config), planner_change_count
            )
            detail = f"{type(error).__name__}: {error}"
            logger.exception(
                "plan phase failed", extra={"run_id": run_id, "attempt": attempt}
            )
            self.deps.store.record_attempt_error(
                run_id, attempt, f"planning failed: {_short(detail)}"
            )
            phase("plan", "failed", detail=_short(detail))
            return {
                "error": f"planning failed: {detail}",
                **_changes_update(state, new_changes),
            }

        self.deps.store.save_plan(run_id, attempt, plan)
        self.deps.store.set_attempt_status(run_id, attempt, "planned")
        phase("plan", "finished", detail=f"attempt {attempt}")
        return {
            "plan": plan.model_dump(mode="json"),
            "error": "",
            **_changes_update(state, new_changes, include_empty=True),
        }

    def _plan(
        self,
        state: StaticState,
        config: dict[str, Any] | None = None,
        *,
        before_change_count: int | None = None,
    ) -> tuple[Plan, list[dict[str, Any]]]:
        run_config = config or {"configurable": {"thread_id": run_id_of(state)}}
        if before_change_count is None:
            before_change_count = len(
                extract_changes(self.deps.planner, run_config)
            )
        result = self.deps.planner.invoke(
            {
                "messages": [{"role": "user", "content": _plan_prompt(state)}],
                "previous_changes": list(state.get("previous_changes", [])),
            },
            config=run_config,
        )
        changes = _changes_since(
            extract_changes(self.deps.planner, run_config, result),
            before_change_count,
        )
        return Plan.model_validate(_structured(result, "planner")), changes


class BuildNode:
    """Author and accept a graph for the plan, or record why it did not."""

    def __init__(self, deps: StaticDeps, *, include_feedback: bool = False) -> None:
        """Bind the node to the builder factory and the store.

        ``include_feedback`` is set when the graph starts at ``build``: the
        builder then receives the previous attempt's error/verdict in its prompt,
        because no planner re-plans between attempts.
        """
        self.deps = deps
        self._include_feedback = include_feedback

    def __call__(self, state: StaticState) -> dict[str, Any]:
        # Imported here so the module stays importable without a configured
        # settings file; only an actual build needs the build budget.
        from config.settings import st

        attempt = state["attempt"]
        run_id = run_id_of(state)
        plan = Plan.model_validate(state["plan"])
        phase("build", "started", detail=f"attempt {attempt}")

        # A build-start graph never runs the planner, so the run and attempt
        # rows may not exist yet. Start them only when missing so a planner
        # phase's status is not reset on the same attempt.
        if self.deps.store.get_attempt(run_id, attempt) is None:
            self.deps.store.start_run(run_id, state["goal"])
            self.deps.store.start_attempt(run_id, attempt)

        # Persist the plan for this attempt before the builder runs, so
        # plan.json exists for every attempt including build-start runs and
        # build failures.
        self.deps.store.save_plan(run_id, attempt, plan)

        with tempfile.TemporaryDirectory(
            prefix=f"stigmergy-{run_id}-{attempt}-"
        ) as scratch:
            session = BuildSession(
                plan=plan,
                run_id=run_id,
                attempt=attempt,
                store=self.deps.store,
                workspace=Path(scratch),
                max_repairs=st.BUILD_MAX_REPAIRS,
                timeout_s=st.SANDBOX_TIMEOUT_S,
            )
            feedback = _feedback(state) if self._include_feedback else ""
            config = {"configurable": {"thread_id": f"{run_id}:build:{attempt}"}}
            agent = None
            new_changes: list[dict[str, Any]] = []
            try:
                agent = self.deps.builder(session=session)
                result = agent.invoke(
                    {
                        "messages": [
                            {"role": "user", "content": _build_prompt(plan, feedback)}
                        ]
                    },
                    config=config,
                )
                new_changes = extract_changes(agent, config, result)
            except GraphBubbleUp:
                raise
            except Exception as error:  # noqa: BLE001 - recorded, then retried
                new_changes = extract_changes(agent, config)
                failure = _failure(session)
                detail = f"{type(error).__name__}: {error}"
                logger.exception(
                    "build phase failed", extra={"run_id": run_id, "attempt": attempt}
                )
                self.deps.store.set_attempt_status(
                    run_id, attempt, "build_failed", _short(detail)
                )
                phase("build", "failed", detail=_short(detail))
                return {
                    "error": f"building failed: {detail}; {failure.detail}",
                    **_changes_update(state, new_changes),
                }

            if not session.accepted:
                failure = _failure(session)
                self.deps.store.set_attempt_status(
                    run_id,
                    attempt,
                    "build_failed",
                    _short(f"{failure.reason}: {failure.detail}"),
                )
                phase("build", "failed", detail=failure.reason)
                return {
                    "error": f"build failed ({failure.reason}): {failure.detail}",
                    **_changes_update(state, new_changes),
                }

            manifest = self.deps.store.load_manifest(run_id, attempt)

        self.deps.store.set_attempt_status(run_id, attempt, "built")
        phase("build", "finished", detail=f"attempt {attempt}")
        return {
            "manifest": manifest.model_dump(mode="json"),
            "error": "",
            **_changes_update(state, new_changes, include_empty=True),
        }


class ExecuteNode:
    """Run the accepted manifest and persist its report."""

    def __init__(self, deps: StaticDeps) -> None:
        """Bind the node to the node factory, the store and the run budget."""
        self.deps = deps

    def __call__(self, state: StaticState) -> dict[str, Any]:
        attempt = state["attempt"]
        run_id = run_id_of(state)
        phase("execute", "started", detail=f"attempt {attempt}")

        new_changes: list[dict[str, Any]] = []
        factory = _with_changes_sink(self.deps.node_factory, new_changes.extend)
        report = run_graph(
            GraphManifest.model_validate(state["manifest"]),
            Plan.model_validate(state["plan"]),
            run_id=run_id,
            attempt=attempt,
            factory=factory,
            recursion_limit=self.deps.recursion_limit,
            # The dynamic graph is a nested run: its own writer is scoped to its
            # namespace, so forward through the one captured here.
            on_event=sink(),
        )
        self.deps.store.save_report(run_id, attempt, report)
        if report.outcome == "completed":
            self.deps.store.set_attempt_status(run_id, attempt, "executed")
        else:
            self.deps.store.set_attempt_status(
                run_id, attempt, "failed", report.summary
            )
        status = "finished" if report.outcome == "completed" else "failed"
        phase("execute", status, detail=_short(report.summary))
        return {
            "report": report.model_dump(mode="json"),
            **_changes_update(state, new_changes, include_empty=True),
        }


class JudgeNode:
    """Judge the report against the plan and persist the verdict."""

    def __init__(self, deps: StaticDeps) -> None:
        """Bind the node to the judger factory and the store."""
        self.deps = deps

    def __call__(self, state: StaticState) -> dict[str, Any]:
        attempt = state["attempt"]
        run_id = run_id_of(state)
        plan = Plan.model_validate(state["plan"])
        phase("judge", "started", detail=f"attempt {attempt}")

        session = JudgerSession(
            plan=plan, run_id=run_id, attempt=attempt, store=self.deps.store
        )
        config = {"configurable": {"thread_id": f"{run_id}:judge:{attempt}"}}
        agent = None
        new_changes: list[dict[str, Any]] = []
        try:
            agent = self.deps.judger(session=session)
            result = agent.invoke(
                {"messages": [{"role": "user", "content": _judge_prompt(attempt)}]},
                config=config,
            )
            new_changes = extract_changes(agent, config, result)
            verdict = Verdict.model_validate(_structured(result, "judger"))
        except GraphBubbleUp:
            raise
        except Exception as error:  # noqa: BLE001 - recorded, then retried
            new_changes = extract_changes(agent, config)
            detail = f"{type(error).__name__}: {error}"
            logger.exception(
                "judge phase failed", extra={"run_id": run_id, "attempt": attempt}
            )
            self.deps.store.record_attempt_error(
                run_id, attempt, f"judging failed: {_short(detail)}"
            )
            phase("judge", "failed", detail=_short(detail))
            return {
                "error": f"judging failed: {detail}",
                **_changes_update(state, new_changes),
            }

        self.deps.store.save_verdict(run_id, attempt, verdict)
        self.deps.store.set_attempt_status(
            run_id,
            attempt,
            "passed" if verdict.passed else "rejected",
            verdict.summary,
        )
        outcome = "passed" if verdict.passed else "not passed"
        phase("judge", "finished", detail=_short(f"{outcome}: {verdict.summary}"))
        return {
            "verdict": verdict.model_dump(mode="json"),
            "error": "",
            **_changes_update(state, new_changes, include_empty=True),
        }


class FinalizeNode:
    """Finish the current attempt and the whole run in the store."""

    def __init__(self, deps: StaticDeps) -> None:
        """Bind the node to the store."""
        self.deps = deps

    def __call__(self, state: StaticState) -> dict[str, Any]:
        """Stamp the final attempt and run statuses and return no state delta."""
        attempt = state["attempt"]
        run_id = run_id_of(state)
        verdict = state.get("verdict") or {}
        error = state.get("error", "")

        if verdict.get("passed") and not error:
            status = "completed"
            reason = str(verdict.get("summary", ""))
        else:
            status = "failed"
            stored = self.deps.store.get_attempt(run_id, attempt)
            attempt_reason = stored.reason if stored is not None else ""
            reason = (
                error
                or str(verdict.get("summary", ""))
                or attempt_reason
                or "the run did not pass"
            )

        self.deps.store.finish_attempt(run_id, attempt, reason)
        self.deps.store.finish_run(run_id, status, reason)
        logger.info(
            "finalized run as %s", status, extra=_context(state)
        )
        return {}


class RetryNode:
    """Advance the attempt counter so the next attempt restarts at the entry phase.

    The previous attempt's error and verdict stay in state on purpose: the
    planner reads them as feedback, and a run that gives up at the attempt budget
    still reports why. A phase that succeeds clears ``error`` itself.
    """

    def __call__(self, state: StaticState) -> dict[str, Any]:
        """Return the delta that starts the next attempt."""
        return {
            "attempt": state["attempt"] + 1,
            "previous_changes": state.get("changes", []),
            "changes": [],
        }


def _with_changes_sink(factory: Any, sink: Any) -> Any:
    """Add a change sink to a factory that supports it, else return it as is."""
    method = getattr(factory, "with_changes_sink", None)
    if callable(method):
        return method(sink)
    return factory


def _changes_update(
    state: StaticState,
    new_changes: list[dict[str, Any]],
    *,
    include_empty: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """The state delta for ``changes``, omitting it when there is nothing to report."""
    combined = [*state.get("changes", []), *new_changes]
    if combined or include_empty:
        return {"changes": combined}
    return {}


def _changes_since(
    changes: list[dict[str, Any]], start: int
) -> list[dict[str, Any]]:
    """Only the records appended after the first ``start`` existing ones.

    The planner's ``changes`` channel is cumulative across attempts on its
    shared thread. If the channel shrank (a fresh planner state) treat all
    returned records as new rather than dropping them.
    """
    if start <= 0:
        return changes
    if len(changes) < start:
        return changes
    return changes[start:]


def _failure(session: BuildSession) -> BuildFailure:
    """Persist and return why this build attempt was not accepted.

    An attempt that never wrote a source cannot use ``BuildSession.fail`` (it
    reports the last checked rung of a source). That case is still a failure
    worth recording, so it is written with the digest of the empty source. A
    failure the session already recorded is kept as it is: it carries the reason
    the attempt used up its budget.
    """
    if session.failure is not None:
        return session.failure
    if session.has_source:
        return session.fail("not_accepted")

    failure = BuildFailure(
        reason="not_accepted",
        attempt=session.attempt,
        repairs=0,
        source_sha256=hashlib.sha256(b"").hexdigest(),
        rung=Rung.SOURCE,
        codes=[],
        detail="the builder returned without writing a graph source",
    )
    session.store.save_failure(session.run_id, session.attempt, failure)
    return failure
