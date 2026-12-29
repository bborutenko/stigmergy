"""The Judger agent: construction only, and no settings import at package load."""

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
    "JUDGER_MODEL": "test/judger",
    "API_PROVIDER": "openrouter",
    "API_KEY": "offline-test-key",
}


@pytest.fixture
def judger_agents(monkeypatch: pytest.MonkeyPatch):
    for name, value in _DUMMY_ENV.items():
        monkeypatch.setenv(name, value)
    import judger.agents as agents

    return agents


def test_build_judger_agent_requires_a_session(judger_agents) -> None:
    with pytest.raises(TypeError):
        judger_agents.build_judger_agent()  # type: ignore[call-arg]


def test_build_judger_agent_constructs_a_compiled_graph(
    judger_agents, tmp_path: Path, sample_plan
) -> None:
    store = SQLiteStore(":memory:")
    store.start_run("run", "goal")
    store.start_attempt("run", 1)
    session = judger_agents.JudgerSession(
        plan=sample_plan,
        run_id="run",
        attempt=1,
        store=store,
    )

    agent = judger_agents.build_judger_agent(session=session)

    assert isinstance(agent, CompiledStateGraph)


def test_judger_agent_exposes_only_restricted_filesystem_tools(
    judger_agents, tmp_path: Path, sample_plan
) -> None:
    from middlewares import RESTRICTED_FILESYSTEM_TOOLS
    from tests.tool_surface import model_visible_tool_names

    store = SQLiteStore(":memory:")
    store.start_run("run", "goal")
    store.start_attempt("run", 1)
    session = judger_agents.JudgerSession(
        plan=sample_plan,
        run_id="run",
        attempt=1,
        store=store,
    )

    agent = judger_agents.build_judger_agent(session=session)
    tools = model_visible_tool_names(agent)

    assert set(RESTRICTED_FILESYSTEM_TOOLS) <= tools
    assert "execute" not in tools
    assert "delete" not in tools
    assert "task" not in tools


def test_judger_prompt_appends_the_database_guide_once() -> None:
    from judger.prompts import JUDGER_SYSTEM_PROMPT
    from storage.description import DATABASE_GUIDE

    prompt = JUDGER_SYSTEM_PROMPT
    assert prompt.count(DATABASE_GUIDE) == 1
    assert prompt.endswith(DATABASE_GUIDE)
    assert prompt.index("You are the Judger") < prompt.index(DATABASE_GUIDE)


def test_importing_judger_does_not_import_settings_or_agents() -> None:
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(SRC)!r})\n"
        "import judger\n"
        "banned = ('settings', 'judger.agents')\n"
        "loaded = [\n"
        "    name for name in sys.modules\n"
        "    if name in banned or name == 'config.settings'"
        " or name.startswith('judger.agents')\n"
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
