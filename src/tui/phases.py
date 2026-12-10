"""Human-readable progress labels for the graph's custom stream events.

The graph reports progress as small JSON-shaped dicts (see ``events.py``): a
``kind`` (``phase`` for one of the fixed phases, ``node`` for one step of the
dynamic graph), a ``name``, a ``status`` and a ``detail``. This module is the
only place that turns them into text the user reads: English, friendly, and
free of code-level identifiers.

It is deliberately pure: a function over a plain dict, with no import of
``graph``, ``events``, ``settings`` or any agent. The TUI must stay importable
without building an agent or reading a settings file.
"""

from __future__ import annotations

NEUTRAL = "Working…"

# Label for a phase that is starting for the first time.
_PHASE_STARTED = {
    "plan": "Planning…",
    "build": "Building the task graph…",
    "execute": "Executing…",
    "judge": "Reviewing the result…",
}

# A retry is a different action for the planner: it refines the previous plan.
_PHASE_RETRY_STARTED = {
    "plan": "Refining the plan",
}

_PHASE_FINISHED = {
    "plan": "Plan ready",
    "build": "Task graph ready",
    "execute": "Execution finished",
    "judge": "Review finished",
}

_PHASE_FAILED = {
    "plan": "Could not produce a plan",
    "build": "Could not build the task graph",
    "execute": "Execution interrupted",
    "judge": "Review failed",
}


def is_phase_event(event: dict) -> bool:
    """True when ``event`` describes one of the fixed phases, not a step."""
    return event.get("kind") == "phase"


def describe_event(event: dict) -> str:
    """Render one progress event as a single English line.

    Unknown kinds, names and statuses fall back to :data:`NEUTRAL`; the only
    identifier ever shown verbatim is a dynamic step's own name. Never raises.
    """
    kind = event.get("kind")
    status = event.get("status")
    name = event.get("name")

    if kind == "phase" and isinstance(name, str):
        return _describe_phase(name, status, str(event.get("detail") or ""))
    if kind == "node" and isinstance(name, str) and name.strip():
        return _describe_node(name, status)
    return NEUTRAL


def _describe_phase(name: str, status: object, detail: str) -> str:
    """Label one fixed phase, folding the attempt number into a retry."""
    if status == "started":
        stem = _PHASE_STARTED.get(name)
        if stem is None:
            return NEUTRAL
        attempt = _attempt_of(detail)
        if attempt <= 1:
            return stem
        stem = _PHASE_RETRY_STARTED.get(name, stem.rstrip("…"))
        return f"{stem} (attempt {attempt})…"
    if status == "finished":
        return _PHASE_FINISHED.get(name, NEUTRAL)
    if status == "failed":
        return _PHASE_FAILED.get(name, NEUTRAL)
    return NEUTRAL


def _describe_node(name: str, status: object) -> str:
    """Label one dynamic step by its (already human-readable) name."""
    if status == "started":
        return f"Running step: {name}"
    if status == "finished":
        return f"Step {name} finished"
    if status == "failed":
        return f"Step {name} failed"
    return NEUTRAL


def _attempt_of(detail: str) -> int:
    """The attempt number carried by a phase detail, defaulting to the first."""
    parts = detail.split()
    if len(parts) == 2 and parts[0] == "attempt" and parts[1].isdigit():
        return int(parts[1])
    return 1
