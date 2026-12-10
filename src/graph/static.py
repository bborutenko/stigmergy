"""The fixed outer graph: plan, build, execute, judge, loop while it fails.

Every run walks the same four phases in the same order. A phase that records an
error skips the rest of the chain and goes straight to the retry decision: the
next attempt starts at ``plan`` with the previous verdict or error as feedback,
until the verdict passes or the attempt budget is spent.

The graph is assembled from injected collaborators (``StaticDeps``) rather than
imported agents, so the whole control flow can be exercised with scripted ones.
Progress reaches the UI as ``events`` phase events; dynamic-node events are
forwarded by the execute phase through the writer it captures for the nested run.

``run_id``: the checkpoint thread id when the caller configures one, otherwise
the id minted once by :func:`initial_state`. Both are stable across the retries
of one run, which is what the artifact paths require.

Known limit: the planner is a compiled graph invoked inside this graph's ``plan``
node, and LangGraph does not bubble an interrupt out of a nested ``invoke()``; it
returns it as an ``__interrupt__`` entry in the nested result instead. The
checkpointer here therefore keeps the run resumable and its state durable, but a
planner ``ask_human`` pause is not yet surfaced as a pause of the static graph.
"""

from __future__ import annotations

import hashlib
import json
from functools import partial
from typing import Any, TypedDict
from uuid import uuid4

from langgraph.checkpoint.memory import MemorySaver
from langgraph.config import get_config
from langgraph.errors import GraphBubbleUp
from langgraph.graph import END, StateGraph
from langgraph.graph.state import CompiledStateGraph

from builder import BuildSession, run_graph
from config.logging import get_logger
from contracts import (
    BuildFailure,
    GraphManifest,
    Plan,
    Rung,
    Verdict,
    as_dict,
)
from events import phase, sink
from judger import JudgerSession

from .deps import StaticDeps

_DETAIL_LIMIT = 200

logger = get_logger(__name__)


class StaticState(TypedDict, total=False):
    """The state one static-graph run carries between phases.

    - ``goal`` — the free-form goal the planner decomposes.
    - ``attempt`` — 1-based attempt number, advanced by the retry node.
    - ``run_id`` — artifact directory name, minted once per run.
    - ``plan`` / ``manifest`` / ``report`` / ``verdict`` — the JSON form of the
      latest artifact each phase produced, so the next phase and the router can
      read it without touching the store.
    - ``error`` — why the current attempt stopped early; empty while on track.
      It survives to END so a run that gave up reports why.
    """

    goal: str
    attempt: int
    run_id: str
    plan: dict[str, Any]
    manifest: dict[str, Any]
    report: dict[str, Any]
    verdict: dict[str, Any]
    error: str


def initial_state(goal: str) -> StaticState:
    """The state a fresh run starts from: the goal, attempt 1 and a run id."""
    return {"goal": goal, "attempt": 1, "run_id": str(uuid4())}


def run_id_of(state: StaticState) -> str:
    """The run id for this invocation: the configured thread id, else the state's.

    The thread id is what a checkpointer and a resumable UI already key a run by,
    so preferring it keeps the artifact directory aligned with the conversation.
    A plain invocation (no config) falls back to the id :func:`initial_state`
    minted, which is stable across the retries because it travels in state.
    """
    try:
        config = get_config()
    except RuntimeError:
        return state["run_id"]
    thread_id = (config.get("configurable") or {}).get("thread_id")
    return str(thread_id) if thread_id else state["run_id"]


class PlanNode:
    """Turn the goal into a plan, or record why it could not."""

    def __init__(self, deps: StaticDeps) -> None:
        """Bind the node to the planner graph and the artifact store."""
        self.deps = deps

    def __call__(self, state: StaticState) -> dict[str, Any]:
        attempt = state["attempt"]
        run_id = run_id_of(state)
        phase("plan", "started", detail=f"attempt {attempt}")
        try:
            plan = self._plan(state)
        except GraphBubbleUp:
            # An interrupt is a pause, not a failure: let the graph stop so a
            # resumed run continues this phase.
            raise
        except Exception as error:  # noqa: BLE001 - recorded, then retried
            detail = f"{type(error).__name__}: {error}"
            logger.exception(
                "plan phase failed", extra={"run_id": run_id, "attempt": attempt}
            )
            phase("plan", "failed", detail=_short(detail))
            return {"error": f"planning failed: {detail}"}

        self.deps.store.save_plan(run_id, attempt, plan)
        phase("plan", "finished", detail=f"attempt {attempt}")
        return {"plan": plan.model_dump(mode="json"), "error": ""}

    def _plan(self, state: StaticState) -> Plan:
        result = self.deps.planner.invoke(
            {"messages": [{"role": "user", "content": _plan_prompt(state)}]},
            config={"configurable": {"thread_id": run_id_of(state)}},
        )
        return Plan.model_validate(_structured(result, "planner"))


class BuildNode:
    """Author and accept a graph for the plan, or record why it did not."""

    def __init__(self, deps: StaticDeps) -> None:
        """Bind the node to the builder factory and the artifact store."""
        self.deps = deps

    def __call__(self, state: StaticState) -> dict[str, Any]:
        # Imported here so the module stays importable without a configured
        # settings file; only an actual build needs the build budget.
        from config.settings import st

        attempt = state["attempt"]
        run_id = run_id_of(state)
        plan = Plan.model_validate(state["plan"])
        phase("build", "started", detail=f"attempt {attempt}")

        session = BuildSession(
            plan=plan,
            run_id=run_id,
            attempt=attempt,
            store=self.deps.store,
            max_repairs=st.BUILD_MAX_REPAIRS,
            timeout_s=st.SANDBOX_TIMEOUT_S,
        )
        try:
            agent = self.deps.builder(session=session)
            agent.invoke(
                {"messages": [{"role": "user", "content": _build_prompt(plan)}]},
                config={"configurable": {"thread_id": f"{run_id}:build:{attempt}"}},
            )
        except GraphBubbleUp:
            raise
        except Exception as error:  # noqa: BLE001 - recorded, then retried
            failure = _failure(session)
            detail = f"{type(error).__name__}: {error}"
            logger.exception(
                "build phase failed", extra={"run_id": run_id, "attempt": attempt}
            )
            phase("build", "failed", detail=_short(detail))
            return {"error": f"building failed: {detail}; {failure.detail}"}

        if not session.accepted:
            failure = _failure(session)
            phase("build", "failed", detail=failure.reason)
            return {"error": f"build failed ({failure.reason}): {failure.detail}"}

        manifest = self.deps.store.load_manifest(run_id, attempt)
        phase("build", "finished", detail=f"attempt {attempt}")
        return {"manifest": manifest.model_dump(mode="json"), "error": ""}


class ExecuteNode:
    """Run the accepted manifest and persist its report."""

    def __init__(self, deps: StaticDeps) -> None:
        """Bind the node to the node factory, the store and the run budget."""
        self.deps = deps

    def __call__(self, state: StaticState) -> dict[str, Any]:
        attempt = state["attempt"]
        run_id = run_id_of(state)
        phase("execute", "started", detail=f"attempt {attempt}")

        report = run_graph(
            GraphManifest.model_validate(state["manifest"]),
            Plan.model_validate(state["plan"]),
            run_id=run_id,
            attempt=attempt,
            factory=self.deps.node_factory,
            recursion_limit=self.deps.recursion_limit,
            # The dynamic graph is a nested run: its own writer is scoped to its
            # namespace, so forward through the one captured here.
            on_event=sink(),
        )
        self.deps.store.save_report(run_id, attempt, report)
        status = "finished" if report.outcome == "completed" else "failed"
        phase("execute", status, detail=_short(report.summary))
        return {"report": report.model_dump(mode="json")}


class JudgeNode:
    """Judge the report against the plan and persist the verdict."""

    def __init__(self, deps: StaticDeps) -> None:
        """Bind the node to the judger factory and the artifact store."""
        self.deps = deps

    def __call__(self, state: StaticState) -> dict[str, Any]:
        attempt = state["attempt"]
        run_id = run_id_of(state)
        plan = Plan.model_validate(state["plan"])
        phase("judge", "started", detail=f"attempt {attempt}")

        session = JudgerSession(
            plan=plan, run_id=run_id, attempt=attempt, store=self.deps.store
        )
        try:
            agent = self.deps.judger(session=session)
            result = agent.invoke(
                {"messages": [{"role": "user", "content": _judge_prompt(attempt)}]},
                config={"configurable": {"thread_id": f"{run_id}:judge:{attempt}"}},
            )
            verdict = Verdict.model_validate(_structured(result, "judger"))
        except GraphBubbleUp:
            raise
        except Exception as error:  # noqa: BLE001 - recorded, then retried
            detail = f"{type(error).__name__}: {error}"
            logger.exception(
                "judge phase failed", extra={"run_id": run_id, "attempt": attempt}
            )
            phase("judge", "failed", detail=_short(detail))
            return {"error": f"judging failed: {detail}"}

        self.deps.store.save_verdict(run_id, attempt, verdict)
        outcome = "passed" if verdict.passed else "not passed"
        phase("judge", "finished", detail=_short(f"{outcome}: {verdict.summary}"))
        return {"verdict": verdict.model_dump(mode="json"), "error": ""}


class RetryNode:
    """Advance the attempt counter so the next attempt starts at ``plan``.

    The previous attempt's error and verdict stay in state on purpose: the
    planner reads them as feedback, and a run that gives up at the attempt budget
    still reports why. A phase that succeeds clears ``error`` itself.
    """

    def __call__(self, state: StaticState) -> dict[str, Any]:
        """Return the delta that starts the next attempt."""
        return {"attempt": state["attempt"] + 1}


def build_static_graph(deps: StaticDeps) -> CompiledStateGraph:
    """Compile the fixed graph over ``deps``, with a checkpointer for interrupts."""
    graph: StateGraph = StateGraph(StaticState)
    graph.add_node("plan", PlanNode(deps))
    graph.add_node("build", BuildNode(deps))
    graph.add_node("execute", ExecuteNode(deps))
    graph.add_node("judge", JudgeNode(deps))
    graph.add_node("retry", RetryNode())

    graph.set_entry_point("plan")
    graph.add_conditional_edges(
        "plan",
        partial(_route_after_node, max_attempts=deps.max_attempts),
        {"build": "build", "retry": "retry", END: END},
    )
    graph.add_conditional_edges(
        "build",
        partial(_route_after_node, max_attempts=deps.max_attempts, next_node="execute"),
        {"execute": "execute", "retry": "retry", END: END},
    )
    graph.add_edge("execute", "judge")
    graph.add_conditional_edges(
        "judge",
        partial(_route_after_judge, max_attempts=deps.max_attempts),
        {"retry": "retry", END: END},
    )
    graph.add_edge("retry", "plan")

    # The checkpointer is what makes a planner ask_human interrupt resumable:
    # the pause is persisted on the thread id the caller passes in config.
    return graph.compile(checkpointer=MemorySaver())


def build_default_graph() -> CompiledStateGraph:
    """Compile the fixed graph over the production collaborators."""
    from .deps import default_deps

    return build_static_graph(default_deps())


def _route_after_node(
    state: StaticState, *, max_attempts: int, next_node: str = "build"
) -> str:
    """Continue to ``next_node`` on success, else retry or stop.

    A failed phase short-circuits the chain: the remaining phases of this attempt
    would only work on artifacts it never produced.
    """
    if not state.get("error"):
        logger.info("routing to %s", next_node, extra=_context(state))
        return next_node
    return _retry_or_end(state, max_attempts)


def _route_after_judge(state: StaticState, *, max_attempts: int) -> str:
    """End on a passing verdict, otherwise retry until the budget is spent."""
    verdict = state.get("verdict") or {}
    if verdict.get("passed"):
        logger.info("routing to END", extra=_context(state))
        return END
    return _retry_or_end(state, max_attempts)


def _retry_or_end(state: StaticState, max_attempts: int) -> str:
    """Another attempt when the budget allows one, else END with the error kept."""
    if state["attempt"] < max_attempts:
        logger.info("routing to retry", extra=_context(state))
        return "retry"
    logger.info("routing to END", extra=_context(state))
    return END


def _context(state: StaticState) -> dict[str, Any]:
    """The run id and attempt a log line should carry, when known.

    :func:`run_id_of` prefers a configured thread id, so a direct routing-helper
    call inside a configured run still logs that id. A state that carries no run
    id of its own (outside any run) falls back to ``-`` instead of raising.
    """
    try:
        run_id = run_id_of(state)
    except KeyError:
        run_id = "-"
    return {"run_id": run_id or "-", "attempt": state.get("attempt", "-")}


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


def _plan_prompt(state: StaticState) -> str:
    """The planner's instruction, carrying the previous attempt's problems."""
    prompt = (
        "Plan the work that completes this goal. The plan is executed by a "
        "generated multi-agent graph, so every task must be self-contained.\n\n"
        f"GOAL\n{state['goal']}"
    )
    feedback = _feedback(state)
    if feedback:
        prompt += "\n\nWHAT THE PREVIOUS ATTEMPT GOT WRONG\n" + feedback
    return prompt


def _feedback(state: StaticState) -> str:
    """The error and verdict of the previous attempt, as plain text."""
    parts: list[str] = []
    error = state.get("error", "")
    if error:
        parts.append(f"The run reported: {error}")
    verdict = state.get("verdict")
    if verdict:
        parts.append(
            "The previous verdict was:\n"
            + json.dumps(verdict, indent=2, ensure_ascii=False)
        )
    return "\n\n".join(parts)


def _build_prompt(plan: Plan) -> str:
    """The builder's instruction for one attempt."""
    return (
        "Author graph.py for this plan, validate it through the check ladder, "
        "and accept it only when the dry run passes.\n\n"
        f"PLAN\n{plan.model_dump_json(indent=2)}"
    )


def _judge_prompt(attempt: int) -> str:
    """The judger's instruction for one attempt."""
    return (
        f"Judge attempt {attempt} against the plan. The plan and the attempt's "
        "artifacts are available through your tools; verify every task against "
        "the artifacts and return the typed Verdict."
    )


def _short(text: str) -> str:
    """Collapse whitespace and cap a detail so one event stays one line."""
    collapsed = " ".join(str(text).split())
    if len(collapsed) <= _DETAIL_LIMIT:
        return collapsed
    return collapsed[: _DETAIL_LIMIT - 1] + "…"


def _structured(result: dict[str, Any], agent: str) -> dict[str, Any]:
    """The typed payload an agent returned, or an error naming the agent.

    An agent that ends without producing its response model leaves nothing to
    read; saying so beats a bare ``KeyError`` in the run's error line.
    """
    payload = result.get("structured_response")
    if payload is None:
        raise RuntimeError(f"the {agent} returned no structured response")
    return as_dict(payload)
