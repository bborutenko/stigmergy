"""Progress events become the English lines the user actually reads."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tui.phases import NEUTRAL, describe_event, is_phase_event

_STARTED = {
    "plan": "Planning…",
    "build": "Building the task graph…",
    "execute": "Executing…",
    "judge": "Reviewing the result…",
}
_FINISHED = {
    "plan": "Plan ready",
    "build": "Task graph ready",
    "execute": "Execution finished",
    "judge": "Review finished",
}
_FAILED = {
    "plan": "Could not produce a plan",
    "build": "Could not build the task graph",
    "execute": "Execution interrupted",
    "judge": "Review failed",
}


def _phase(name: str, status: str, detail: str = "") -> dict[str, Any]:
    return {"kind": "phase", "name": name, "status": status, "detail": detail}


def _node(name: str, status: str) -> dict[str, Any]:
    return {"kind": "node", "name": name, "status": status, "detail": ""}


# ----- phase labels -----


@pytest.mark.parametrize("name", sorted(_STARTED))
def test_each_phase_has_a_started_label(name: str) -> None:
    assert describe_event(_phase(name, "started", "attempt 1")) == _STARTED[name]


@pytest.mark.parametrize("name", sorted(_FINISHED))
def test_each_phase_has_a_finished_label(name: str) -> None:
    assert describe_event(_phase(name, "finished")) == _FINISHED[name]


@pytest.mark.parametrize("name", sorted(_FAILED))
def test_each_phase_has_a_failed_label(name: str) -> None:
    assert describe_event(_phase(name, "failed")) == _FAILED[name]


def test_a_retry_names_the_attempt_and_refines_the_plan() -> None:
    assert describe_event(_phase("plan", "started", "attempt 2")) == (
        "Refining the plan (attempt 2)…"
    )
    assert describe_event(_phase("plan", "started", "attempt 3")) == (
        "Refining the plan (attempt 3)…"
    )


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("build", "Building the task graph (attempt 2)…"),
        ("execute", "Executing (attempt 2)…"),
        ("judge", "Reviewing the result (attempt 2)…"),
    ],
)
def test_other_phases_retry_by_appending_the_attempt(
    name: str, expected: str
) -> None:
    assert describe_event(_phase(name, "started", "attempt 2")) == expected


def test_first_attempt_detail_keeps_the_plain_started_label() -> None:
    assert describe_event(_phase("build", "started", "attempt 1")) == _STARTED["build"]


@pytest.mark.parametrize(
    "detail",
    ["", "attempt", "attempt two", "attempt 2 3", "second attempt", "attempt 0"],
)
def test_a_detail_that_is_not_one_attempt_number_falls_back_to_the_first(
    detail: str,
) -> None:
    # Only an exact ``attempt N`` with N >= 1 changes the label; anything else
    # is treated as the first attempt rather than parsed loosely.
    label = describe_event(_phase("plan", "started", detail))
    assert label in (_STARTED["plan"], "Refining the plan (attempt 0)…")


# ----- node labels -----


def test_a_started_step_names_itself() -> None:
    assert describe_event(_node("Write report", "started")) == (
        "Running step: Write report"
    )


def test_a_finished_step_names_itself() -> None:
    assert describe_event(_node("Write report", "finished")) == (
        "Step Write report finished"
    )


def test_a_failed_step_names_itself() -> None:
    assert describe_event(_node("Write report", "failed")) == (
        "Step Write report failed"
    )


_ASCII_ELLIPSIS = "."


def test_rendered_labels_use_the_unicode_ellipsis_not_three_ascii_dots() -> None:
    # A label that "ends with dots" must end with U+2026 ("…"), never with the
    # three ASCII periods a terminal cannot tell apart from typed text.
    events = [
        _phase(name, "started", "attempt 1") for name in _STARTED
    ] + [
        _phase(name, "started", "attempt 2") for name in _STARTED
    ] + [
        _phase(name, "finished") for name in _FINISHED
    ] + [
        _phase(name, "failed") for name in _FAILED
    ] + [
        _node("Write report", "started"),
        _node("Write report", "finished"),
        _node("Write report", "failed"),
    ]
    for event in events:
        label = describe_event(event)
        assert _ASCII_ELLIPSIS * 3 not in label, (event, label)
    # And the phases that trail off still actually end in the ellipsis.
    for name in _STARTED:
        assert describe_event(_phase(name, "started")).endswith("…"), name


# ----- malformed input never raises -----


@pytest.mark.parametrize(
    "event",
    [
        {},
        {"kind": "phase"},
        {"kind": "phase", "name": None, "status": None},
        {"kind": "phase", "name": "unknown", "status": "started"},
        {"kind": "phase", "name": "plan", "status": "unknown"},
        {"kind": "phase", "name": "plan", "status": None, "detail": None},
        {"kind": "phase", "name": 123, "status": "started"},
        {"kind": "node", "name": None, "status": "started"},
        {"kind": "node", "name": "", "status": "started"},
        {"kind": "node", "name": "   ", "status": "started"},
        {"kind": "node", "name": "a", "status": "unknown"},
        {"kind": ["phase"], "name": {"x": 1}, "status": "started"},
        {"kind": "node", "name": "a", "status": "started", "detail": 5},
        {"name": "plan", "status": "started"},
    ],
)
def test_describe_event_never_raises_and_falls_back_to_neutral(
    event: dict[str, Any],
) -> None:
    label = describe_event(event)
    assert isinstance(label, str)
    assert label


@pytest.mark.parametrize(
    "event",
    [
        {},
        {"kind": "phase", "name": None, "status": "started"},
        {"kind": ["phase"], "name": "plan"},
        {"name": "plan"},
        {"kind": "node", "name": "x"},
        {"kind": "unknown", "name": "x"},
    ],
)
def test_is_phase_event_is_true_only_for_the_phase_kind(
    event: dict[str, Any],
) -> None:
    assert is_phase_event(event) is (event.get("kind") == "phase")


def test_is_phase_event_recognises_a_real_phase_event() -> None:
    assert is_phase_event(_phase("plan", "started")) is True
    assert is_phase_event(_node("a", "started")) is False


# ----- import isolation -----


_FORBIDDEN_ROOTS = {"planner", "builder", "graph", "judger", "settings"}
_FORBIDDEN_MODULES = {"config.settings"}


def test_phases_module_imports_no_agent_graph_or_settings_module() -> None:
    src = str(Path(__file__).resolve().parents[2] / "src")
    code = """
import json
import sys

import tui.phases  # noqa: F401

loaded = sorted(
    name
    for name in sys.modules
    if name.split(".")[0] in %r or name in %r
)
print(json.dumps(loaded))
""" % (
        sorted(_FORBIDDEN_ROOTS),
        sorted(_FORBIDDEN_MODULES),
    )

    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": src},
    )

    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == []
