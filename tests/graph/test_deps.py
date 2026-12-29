"""default_deps: the production collaborators are read from settings."""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

import pytest

from graph.deps import default_deps
from graph.dynamic import GeneralNodeFactory
from storage import SQLiteStore
from workspace import db_path


def _fake_agent_module(name: str, attr: str, value: Any) -> types.ModuleType:
    module = types.ModuleType(name)
    setattr(module, attr, value)
    return module


def test_default_deps_wires_the_production_collaborators_from_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The real agent factories import provider packages and construct models.
    # The graph only needs the callables, so inject inert stand-ins.
    planner_sentinel = object()

    def build_builder(*, session: Any) -> Any:  # pragma: no cover - never called
        raise AssertionError("builder factory must not run")

    def build_judger(*, session: Any) -> Any:  # pragma: no cover - never called
        raise AssertionError("judger factory must not run")

    fake_package = types.ModuleType("planner")
    fake_package.__path__ = []  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "planner", fake_package)
    monkeypatch.setitem(
        sys.modules,
        "planner.agents",
        _fake_agent_module("planner.agents", "planner", planner_sentinel),
    )
    monkeypatch.setitem(
        sys.modules,
        "builder.agents",
        _fake_agent_module("builder.agents", "build_builder_agent", build_builder),
    )
    monkeypatch.setitem(
        sys.modules,
        "judger.agents",
        _fake_agent_module("judger.agents", "build_judger_agent", build_judger),
    )

    import config.settings as settings

    monkeypatch.setattr(settings.st, "BUILD_MAX_ATTEMPTS", 7)
    monkeypatch.setattr(settings.st, "GRAPH_RECURSION_LIMIT", 11)
    monkeypatch.setattr(settings.st, "WORKSPACE_ROOT", str(tmp_path / "workspace"))
    monkeypatch.setattr(settings.st, "DB_PATH", ".stigmergy/stigmergy.db")

    deps = default_deps()

    assert deps.planner is planner_sentinel
    assert deps.builder is build_builder
    assert deps.judger is build_judger
    assert isinstance(deps.node_factory, GeneralNodeFactory)
    # The store is the SQLite database under the configured workspace, not a
    # repo-relative default: moving ``--workspace`` moves the database with the
    # agents' file tools.
    assert isinstance(deps.store, SQLiteStore)
    expected_db = (tmp_path / "workspace").resolve() / ".stigmergy" / "stigmergy.db"
    assert db_path() == expected_db
    assert expected_db.is_file()
    assert deps.max_attempts == 7
    assert deps.recursion_limit == 11
    deps.store.close()
