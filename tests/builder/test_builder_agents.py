"""The Builder agent: construction only, and no settings import at package load."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from langgraph.graph.state import CompiledStateGraph

from storage import SQLiteStore

SRC = Path(__file__).resolve().parents[2] / "src"

_DUMMY_ENV = {
    "PLANNER_MODEL": "test/model",
    "GENERAL_MODEL": "test/model",
    "BUILDER_MODEL": "test/builder",
    "API_PROVIDER": "openrouter",
    "API_KEY": "offline-test-key",
}


@pytest.fixture
def builder_agents(monkeypatch: pytest.MonkeyPatch):
    for name, value in _DUMMY_ENV.items():
        monkeypatch.setenv(name, value)
    import builder.agents as agents

    return agents


def test_build_builder_agent_requires_a_session(builder_agents) -> None:
    with pytest.raises(TypeError):
        builder_agents.build_builder_agent()  # type: ignore[call-arg]


def test_build_builder_agent_constructs_a_compiled_graph(
    builder_agents, tmp_path: Path, sample_plan
) -> None:
    store = SQLiteStore(":memory:")
    store.start_run("run", "goal")
    store.start_attempt("run", 1)
    session = builder_agents.BuildSession(
        plan=sample_plan,
        run_id="run",
        attempt=1,
        store=store,
        workspace=tmp_path,
        max_repairs=5,
        timeout_s=30.0,
    )

    agent = builder_agents.build_builder_agent(session=session)

    assert isinstance(agent, CompiledStateGraph)


def test_builder_agent_exposes_only_restricted_filesystem_tools(
    builder_agents, tmp_path: Path, sample_plan
) -> None:
    from middlewares import RESTRICTED_FILESYSTEM_TOOLS
    from tests.tool_surface import model_visible_tool_names

    store = SQLiteStore(":memory:")
    store.start_run("run", "goal")
    store.start_attempt("run", 1)
    session = builder_agents.BuildSession(
        plan=sample_plan,
        run_id="run",
        attempt=1,
        store=store,
        workspace=tmp_path,
        max_repairs=5,
        timeout_s=30.0,
    )

    agent = builder_agents.build_builder_agent(session=session)
    tools = model_visible_tool_names(agent)

    assert set(RESTRICTED_FILESYSTEM_TOOLS) <= tools
    assert "execute" not in tools
    assert "delete" not in tools
    assert "task" not in tools


def test_builder_agent_forwards_model_client_kwargs(
    builder_agents, tmp_path: Path, sample_plan, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    sentinel_kwargs = {
        "api_key": "offline-test-key",
        "base_url": "https://example.invalid/v1",
        "default_headers": {
            "x-opencode-session": "ses_" + "0" * 32,
            "User-Agent": "stigmergy/1.0",
        },
    }
    captured: dict[str, object] = {}
    model_sentinel = object()

    def fake_init_chat_model(model: str, **kwargs):
        captured["model"] = model
        captured["kwargs"] = kwargs
        return model_sentinel

    def fake_create_deep_agent(**kwargs):
        captured["agent_model"] = kwargs["model"]
        return object()

    monkeypatch.setattr(builder_agents, "init_chat_model", fake_init_chat_model)
    monkeypatch.setattr(builder_agents, "create_deep_agent", fake_create_deep_agent)
    monkeypatch.setattr(
        builder_agents,
        "st",
        SimpleNamespace(
            builder_model="openrouter:builder/model",
            model_client_kwargs=sentinel_kwargs,
        ),
    )

    store = SQLiteStore(":memory:")
    store.start_run("run", "goal")
    store.start_attempt("run", 1)
    session = builder_agents.BuildSession(
        plan=sample_plan,
        run_id="run",
        attempt=1,
        store=store,
        workspace=tmp_path,
        max_repairs=5,
        timeout_s=30.0,
    )

    builder_agents.build_builder_agent(session=session)

    assert captured["model"] == "openrouter:builder/model"
    assert captured["kwargs"] == sentinel_kwargs
    assert captured["agent_model"] is model_sentinel


def test_importing_builder_does_not_import_settings() -> None:
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(SRC)!r})\n"
        "import builder\n"
        "banned = ('settings', 'general')\n"
        "loaded = [\n"
        "    name for name in sys.modules\n"
        "    if name.split('.')[0] in banned or name == 'config.settings'\n"
        "]\n"
        "assert not loaded, loaded\n"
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
