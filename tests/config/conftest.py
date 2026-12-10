"""Offline configuration for the config-package tests.

``configure_logging`` reads the application settings lazily, so the dummy values
below must exist before ``config.settings`` is first imported. No provider is ever
contacted, and ``_env_file=None`` is not needed because the settings class only
needs these required fields to construct.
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
    "WORKSPACE_ROOT": ".",
}


@pytest.fixture(autouse=True)
def _offline_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in _DUMMY_ENV.items():
        monkeypatch.setenv(name, value)
