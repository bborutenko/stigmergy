"""The Judger agent: construction only, and no settings import at package load."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from langgraph.graph.state import CompiledStateGraph

from storage import ArtifactStore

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
    session = judger_agents.JudgerSession(
        plan=sample_plan,
        run_id="run",
        attempt=1,
        store=ArtifactStore(tmp_path / "runs"),
    )

    agent = judger_agents.build_judger_agent(session=session)

    assert isinstance(agent, CompiledStateGraph)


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
