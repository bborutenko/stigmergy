"""Build-relevant settings: defaults, bounds and the derived model id."""

from __future__ import annotations

import pytest
from pydantic import ValidationError


def _settings(**overrides: object):
    # Import lazily so the test controls the environment before the module-level
    # ``st = Settings()`` runs, and so no real ``.env`` is needed.
    from settings import Settings

    values: dict[str, object] = {
        "PLANNER_MODEL": "planner/model",
        "GENERAL_MODEL": "general/model",
        "BUILDER_MODEL": "builder/model",
        "API_PROVIDER": "testprovider",
        "API_KEY": "offline-test-key",
    }
    values.update(overrides)
    return Settings(**values)


@pytest.fixture(autouse=True)
def _full_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # The module reads settings at import time; give it complete dummy values so
    # importing ``settings`` never depends on a checked-in ``.env``. ``openrouter``
    # is a real provider, so a later agent-construction test that reuses the
    # module-level ``st`` still resolves.
    for name, value in {
        "PLANNER_MODEL": "planner/model",
        "GENERAL_MODEL": "general/model",
        "BUILDER_MODEL": "builder/model",
        "API_PROVIDER": "openrouter",
        "API_KEY": "offline-test-key",
    }.items():
        monkeypatch.setenv(name, value)


def test_build_defaults() -> None:
    settings = _settings()
    assert settings.BUILD_MAX_REPAIRS == 5
    assert settings.BUILD_MAX_ATTEMPTS == 3
    assert settings.SANDBOX_TIMEOUT_S == 20.0


def test_build_defaults_can_be_overridden() -> None:
    settings = _settings(BUILD_MAX_REPAIRS=9, BUILD_MAX_ATTEMPTS=4, SANDBOX_TIMEOUT_S=2.5)
    assert settings.BUILD_MAX_REPAIRS == 9
    assert settings.BUILD_MAX_ATTEMPTS == 4
    assert settings.SANDBOX_TIMEOUT_S == 2.5


@pytest.mark.parametrize("field", ["BUILD_MAX_REPAIRS", "BUILD_MAX_ATTEMPTS"])
@pytest.mark.parametrize("value", [0, -1])
def test_repair_and_attempt_bounds_must_be_positive(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        _settings(**{field: value})


@pytest.mark.parametrize("value", [0.0, -0.1])
def test_sandbox_timeout_must_be_strictly_positive(value: float) -> None:
    with pytest.raises(ValidationError):
        _settings(SANDBOX_TIMEOUT_S=value)


def test_builder_model_joins_provider_and_model() -> None:
    settings = _settings(API_PROVIDER="openrouter", BUILDER_MODEL="deepseek/v4")
    assert settings.builder_model == "openrouter:deepseek/v4"
    assert settings.builder_model == f"{settings.API_PROVIDER}:{settings.BUILDER_MODEL}"
