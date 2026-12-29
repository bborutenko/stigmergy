"""Planner state, middleware stack, and the read_changes tool.

Everything here is offline and importable without settings: the planner state
and middleware module must stay free of ``config.settings`` / ``planner.agents``.
"""

from __future__ import annotations

import operator
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import NotRequired, get_origin, get_type_hints

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
import workspace
import workspace.formatting
from middlewares import ChangeMiddleware, ReadCacheMiddleware
from planner.middlewares import PlannerState, planner_middlewares
from planner.prompts import SYSTEM_PROMPT
from planner.tools import read_changes

SRC = Path(__file__).resolve().parents[2] / "src"

_RECORDS = [
    {
        "path": "/a.txt",
        "tool": "write_file",
        "status": "created",
        "diff": "--- /dev/null\n+++ b/a.txt\n@@ -0,0 +1 @@\n+alpha",
    },
    {
        "path": "/b.txt",
        "tool": "edit_file",
        "status": "modified",
        "diff": "--- a/b.txt\n+++ b/b.txt\n@@ -1 +1 @@\n-old\n+new",
    },
]


def _runtime(state: dict) -> SimpleNamespace:
    return SimpleNamespace(state=state)


def _call_read_changes(records, **kwargs):
    state = {} if records is None else {"previous_changes": records}
    return read_changes.func(_runtime(state), **kwargs)


# ----- PlannerState -----


def test_planner_state_declares_changes_and_previous_changes() -> None:
    hints = get_type_hints(PlannerState, include_extras=True)

    assert "changes" in hints
    assert "previous_changes" in hints
    assert operator.add in hints["changes"].__metadata__
    assert get_origin(hints["previous_changes"]) is NotRequired
    # previous_changes is a plain last-value field: no reducer metadata.
    assert not getattr(hints["previous_changes"], "__metadata__", ())


def test_previous_changes_is_replaced_on_the_next_invoke_with_the_same_thread() -> None:
    graph = StateGraph(PlannerState)
    graph.add_node("noop", lambda state: {})
    graph.add_edge(START, "noop")
    graph.add_edge("noop", END)
    app = graph.compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "planner-thread"}}

    app.invoke(
        {"messages": [], "previous_changes": [{"path": "/old.txt"}]}, config
    )
    assert app.get_state(config).values["previous_changes"] == [
        {"path": "/old.txt"}
    ]

    app.invoke({"messages": [], "previous_changes": [{"path": "/new.txt"}]}, config)
    assert app.get_state(config).values["previous_changes"] == [
        {"path": "/new.txt"}
    ]

    # Passing an empty list clears the old attempt's log instead of leaving it.
    app.invoke({"messages": [], "previous_changes": []}, config)
    assert app.get_state(config).values["previous_changes"] == []


# ----- planner_middlewares -----


def test_planner_middlewares_is_the_workspace_stack_in_order() -> None:
    stack = planner_middlewares()

    assert [type(item).__name__ for item in stack] == [
        "TodoListMiddleware",
        "ReadCacheMiddleware",
        "ChangeMiddleware",
    ]
    assert isinstance(stack[1], ReadCacheMiddleware)
    assert isinstance(stack[2], ChangeMiddleware)


def test_planner_middlewares_returns_fresh_instances() -> None:
    first = planner_middlewares()
    second = planner_middlewares()

    assert first is not second
    assert all(a is not b for a, b in zip(first, second))


# ----- read_changes tool -----


def test_read_changes_is_a_tool_named_read_changes_with_runtime_access() -> None:
    import inspect

    assert read_changes.name == "read_changes"
    assert "runtime" in inspect.signature(read_changes.func).parameters
    assert set(read_changes.args) == {"path", "offset", "limit"}


def test_read_changes_renders_previous_changes_from_state() -> None:
    text = _call_read_changes(_RECORDS)

    assert "Changes 1-2 of 2" in text
    assert "[1] created /a.txt (write_file)" in text
    assert "[2] modified /b.txt (edit_file)" in text
    assert "+alpha" in text
    assert "-old" in text
    assert "+new" in text


def test_read_changes_returns_empty_message_for_no_previous_changes() -> None:
    assert _call_read_changes(None) == "No changes recorded."
    assert _call_read_changes([]) == "No changes recorded."
    assert _call_read_changes("not a list") == "No changes recorded."


def test_read_changes_filters_by_path() -> None:
    text = _call_read_changes(_RECORDS, path="/b.txt")

    assert "Changes 1-1 of 1 (path=/b.txt)" in text
    assert "/b.txt" in text
    assert "/a.txt" not in text
    assert _call_read_changes(_RECORDS, path="b.txt").count("/b.txt") >= 1
    assert _call_read_changes(_RECORDS, path="/missing.txt") == (
        "No changes recorded for path '/missing.txt'."
    )


def test_read_changes_paginates_with_offset_and_limit() -> None:
    first = _call_read_changes(_RECORDS, limit=1)
    assert "Changes 1-1 of 2" in first
    assert "/a.txt" in first
    assert "/b.txt" not in first
    assert "offset=1" in first

    second = _call_read_changes(_RECORDS, offset=1, limit=1)
    assert "Changes 2-2 of 2" in second
    assert "/b.txt" in second
    assert "more change(s)" not in second

    exhausted = _call_read_changes(_RECORDS, offset=10)
    assert exhausted == "No changes at offset 10 (2 recorded)."


def test_read_changes_clamps_a_huge_limit_to_the_cap() -> None:
    records = [
        {"path": f"/{i}.txt", "tool": "write_file", "status": "created", "diff": "+x"}
        for i in range(workspace.MAX_CHANGES_LIMIT + 5)
    ]

    text = _call_read_changes(records, limit=9999)

    assert f"Changes 1-{workspace.MAX_CHANGES_LIMIT} of {len(records)}" in text
    assert f"offset={workspace.MAX_CHANGES_LIMIT}" in text


def test_read_changes_output_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workspace.formatting, "MAX_CHANGES_OUTPUT_CHARS", 400)
    records = [
        {"path": f"/{i}.txt", "tool": "write_file", "status": "created", "diff": "x" * 1000}
        for i in range(5)
    ]

    text = _call_read_changes(records)

    assert "Changes 1-1 of 5" in text
    assert "/0.txt" in text
    assert "/4.txt" not in text
    assert "offset=1" in text


@pytest.mark.parametrize("offset", [-1, -5])
def test_read_changes_rejects_a_negative_offset(offset: int) -> None:
    with pytest.raises(ValueError, match="offset"):
        _call_read_changes(_RECORDS, offset=offset)


@pytest.mark.parametrize("limit", [0, -1])
def test_read_changes_rejects_non_positive_limits(limit: int) -> None:
    with pytest.raises(ValueError, match="limit"):
        _call_read_changes(_RECORDS, limit=limit)


# ----- prompt -----


def test_planner_system_prompt_mentions_read_changes_and_previous_changes() -> None:
    assert "read_changes" in SYSTEM_PROMPT
    assert "previous_changes" in SYSTEM_PROMPT
    assert "already read" in SYSTEM_PROMPT


# ----- lazy import: no settings needed -----


def test_planner_middlewares_and_tools_import_without_settings_or_api_key() -> None:
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(SRC)!r})\n"
        "import planner.middlewares\n"
        "import planner.tools\n"
        "banned = ('config.settings', 'planner.agents')\n"
        "loaded = [\n"
        "    name for name in sys.modules\n"
        "    if name in banned or name.startswith('planner.agents')\n"
        "]\n"
        "assert not loaded, loaded\n"
        "from planner.middlewares import PlannerState, planner_middlewares\n"
        "from planner.tools import read_changes\n"
        "assert 'previous_changes' in PlannerState.__annotations__ or hasattr(PlannerState, '__required_keys__')\n"
        "assert len(planner_middlewares()) == 3\n"
        "assert read_changes.name == 'read_changes'\n"
        "print('ok')\n"
    )
    env = {"PATH": "/usr/bin:/bin"}  # deliberately no API key and no .env
    completed = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "ok"
