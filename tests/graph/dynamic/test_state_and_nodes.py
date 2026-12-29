"""Reducer, fake-factory and general-factory behaviour."""

from __future__ import annotations

import sys
import types
from typing import Any

import pytest

from graph.dynamic import (
    FakeNodeFactory,
    GeneralNodeFactory,
    merge_outputs,
    pair_key,
    sum_counts,
)
from contracts import NodeBudget, NodeManifest, NodeResult


def _manifest_node(node_id: str) -> NodeManifest:
    return NodeManifest(
        id=node_id,
        task_id="1",
        skills=["read_file"],
        instructions="do it",
        output_schema=NodeResult.model_json_schema(),
        budget=NodeBudget(max_steps=1, max_input_tokens=1, max_output_tokens=1),
    )


def test_sum_counts_sums_per_key() -> None:
    left = {"a->b": 1, "b->c": 2}
    right = {"a->b": 3, "c->d": 1}
    assert sum_counts(left, right) == {"a->b": 4, "b->c": 2, "c->d": 1}


def test_sum_counts_handles_empty_sides() -> None:
    assert sum_counts({}, {"a": 1}) == {"a": 1}
    assert sum_counts({"a": 1}, {}) == {"a": 1}


def test_merge_outputs_merges_per_key() -> None:
    left = {"a": {"summary": "old"}, "b": {"summary": "bee"}}
    right = {"a": {"summary": "new"}, "c": {"summary": "see"}}
    assert merge_outputs(left, right) == {
        "a": {"summary": "new"},
        "b": {"summary": "bee"},
        "c": {"summary": "see"},
    }


def test_pair_key() -> None:
    assert pair_key("write", "review") == "write->review"


def test_fake_factory_repeats_last_result_and_records_calls() -> None:
    scripts = {"a": [{"summary": "one", "next_node": "END", "reason": "r"}]}
    factory = FakeNodeFactory(scripts)
    invoke = factory(_manifest_node("a"))

    first = invoke("prompt 1")
    second = invoke("prompt 2")
    third = invoke("prompt 3")

    assert first == second == third == scripts["a"][0]
    assert factory.calls == [
        ("a", "prompt 1"),
        ("a", "prompt 2"),
        ("a", "prompt 3"),
    ]
    # The caller's list is copied, not consumed or mutated.
    assert scripts["a"] == [{"summary": "one", "next_node": "END", "reason": "r"}]


def test_fake_factory_without_a_script_raises() -> None:
    factory = FakeNodeFactory({})
    invoke = factory(_manifest_node("missing"))
    try:
        invoke("prompt")
    except KeyError as error:
        assert "missing" in str(error)
    else:  # pragma: no cover - the call must raise
        raise AssertionError("FakeNodeFactory returned a result it was not scripted for")


class _FakeAgent:
    """Stands in for a compiled General agent: returns one fixed typed answer."""

    def __init__(self, response: Any) -> None:
        self._response = response

    def invoke(self, messages: Any, config: Any) -> dict[str, Any]:
        return {"structured_response": self._response}


def _fake_general_factory(monkeypatch: pytest.MonkeyPatch, response: Any) -> GeneralNodeFactory:
    """Build a GeneralNodeFactory whose agent seam returns ``response``.

    ``general.agents`` reads settings (and therefore an API key) at import time,
    so the module is replaced before the factory's lazy import runs. The factory
    under test — prompt handling, invocation, normalisation — stays real.
    """
    general = types.ModuleType("general")
    agents = types.ModuleType("general.agents")

    def build_general_agent(**kwargs: Any) -> _FakeAgent:
        assert set(kwargs) == {"instructions", "output_schema"}
        return _FakeAgent(response)

    agents.build_general_agent = build_general_agent  # type: ignore[attr-defined]
    general.agents = agents  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "general", general)
    monkeypatch.setitem(sys.modules, "general.agents", agents)
    return GeneralNodeFactory()


def test_general_node_factory_normalises_a_model_structured_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = NodeResult(summary="done", next_node="END", reason="finished")
    factory = _fake_general_factory(monkeypatch, response)

    result = factory(_manifest_node("a"))("prompt")

    assert result == {
        "summary": "done",
        "next_node": "END",
        "reason": "finished",
        "problem": None,
    }
    assert type(result) is dict


def test_general_node_factory_normalises_a_mapping_structured_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = {"summary": "done", "next_node": "END", "reason": "finished"}
    factory = _fake_general_factory(monkeypatch, response)

    result = factory(_manifest_node("a"))("prompt")

    assert result == response
    assert result is not response


@pytest.mark.parametrize("response", [42, None])
def test_general_node_factory_rejects_a_non_model_non_mapping_response(
    monkeypatch: pytest.MonkeyPatch, response: object
) -> None:
    factory = _fake_general_factory(monkeypatch, response)

    with pytest.raises(TypeError):
        factory(_manifest_node("a"))("prompt")


class _ChangingAgent:
    """A fake General agent that reports changes from its state."""

    def __init__(
        self,
        response: Any,
        changes: list[dict[str, Any]],
        error: Exception | None,
    ) -> None:
        self._response = response
        self._changes = list(changes)
        self._error = error

    def invoke(self, messages: Any, config: Any) -> dict[str, Any]:
        if self._error is not None:
            raise self._error
        return {
            "structured_response": self._response,
            "changes": list(self._changes),
        }

    def get_state(self, config: Any) -> Any:
        from types import SimpleNamespace

        return SimpleNamespace(values={"changes": list(self._changes)})


def _fake_changing_general_factory(
    monkeypatch: pytest.MonkeyPatch,
    *,
    response: Any = None,
    changes: list[dict[str, Any]] | None = None,
    error: Exception | None = None,
) -> tuple[GeneralNodeFactory, list[dict[str, Any]]]:
    """Build a real GeneralNodeFactory over an agent that records changes."""
    general = types.ModuleType("general")
    agents = types.ModuleType("general.agents")
    recorded_changes = list(changes or [])

    def build_general_agent(**kwargs: Any) -> _ChangingAgent:
        assert set(kwargs) == {"instructions", "output_schema"}
        return _ChangingAgent(response, recorded_changes, error)

    agents.build_general_agent = build_general_agent  # type: ignore[attr-defined]
    general.agents = agents  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "general", general)
    monkeypatch.setitem(sys.modules, "general.agents", agents)
    return GeneralNodeFactory(), recorded_changes


def test_with_changes_sink_returns_a_new_factory_and_leaves_the_original_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = NodeResult(summary="done", next_node="END", reason="finished")
    changes = [{"path": "/a.txt", "tool": "write_file", "status": "created", "diff": "+a"}]
    factory, _ = _fake_changing_general_factory(
        monkeypatch, response=response, changes=changes
    )
    delivered: list[list[dict[str, Any]]] = []

    derived = factory.with_changes_sink(delivered.append)

    assert isinstance(derived, GeneralNodeFactory)
    assert derived is not factory
    # The original factory stays sink-free: invoking it reports nothing.
    assert factory(_manifest_node("a"))("prompt") == {
        "summary": "done",
        "next_node": "END",
        "reason": "finished",
        "problem": None,
    }
    assert delivered == []
    assert factory._changes_sink is None
    assert derived._changes_sink == delivered.append


def test_with_changes_sink_forwards_changes_on_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = NodeResult(summary="done", next_node="END", reason="finished")
    changes = [
        {"path": "/a.txt", "tool": "write_file", "status": "created", "diff": "+a"},
        {"path": "/b.txt", "tool": "edit_file", "status": "modified", "diff": "-x\n+y"},
    ]
    factory, _ = _fake_changing_general_factory(
        monkeypatch, response=response, changes=changes
    )
    delivered: list[list[dict[str, Any]]] = []

    result = factory.with_changes_sink(delivered.append)(_manifest_node("a"))("prompt")

    assert result == {
        "summary": "done",
        "next_node": "END",
        "reason": "finished",
        "problem": None,
    }
    assert delivered == [changes]


def test_with_changes_sink_forwards_partial_changes_on_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    changes = [
        {"path": "/partial.txt", "tool": "edit_file", "status": "modified", "diff": "+p"}
    ]
    factory, _ = _fake_changing_general_factory(
        monkeypatch,
        response=None,
        changes=changes,
        error=RuntimeError("node exploded"),
    )
    delivered: list[list[dict[str, Any]]] = []

    with pytest.raises(RuntimeError, match="node exploded"):
        factory.with_changes_sink(delivered.append)(_manifest_node("a"))("prompt")

    assert delivered == [changes]


def test_with_changes_sink_does_not_mutate_the_receiver_sink() -> None:
    factory = GeneralNodeFactory()
    delivered: list[list[dict[str, Any]]] = []

    derived = factory.with_changes_sink(delivered.append)

    assert factory._changes_sink is None
    assert derived._changes_sink == delivered.append

    other: list[list[dict[str, Any]]] = []
    derived_again = derived.with_changes_sink(other.append)
    assert derived._changes_sink == delivered.append
    assert derived_again._changes_sink == other.append
