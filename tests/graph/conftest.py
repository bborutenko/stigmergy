"""Offline configuration for the static-graph tests.

The graph imports ``settings`` lazily inside its build node, so no API key is
needed at import time; these dummy values satisfy the settings model when the
node actually runs. No provider is ever contacted.
"""

from __future__ import annotations

import pytest

_DUMMY_ENV = {
    "PLANNER_MODEL": "test/planner",
    "GENERAL_MODEL": "test/general",
    "BUILDER_MODEL": "test/builder",
    "JUDGER_MODEL": "test/judger",
    "API_PROVIDER": "openrouter",
    "API_KEY": "offline-test-key",
}


@pytest.fixture(autouse=True)
def _offline_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in _DUMMY_ENV.items():
        monkeypatch.setenv(name, value)
