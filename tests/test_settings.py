"""Build-relevant settings: defaults, bounds and the derived model id."""

from __future__ import annotations

from pathlib import Path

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
        "JUDGER_MODEL": "judger/model",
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
        "JUDGER_MODEL": "judger/model",
        "API_PROVIDER": "openrouter",
        "API_KEY": "offline-test-key",
        "WORKSPACE_ROOT": ".",
    }.items():
        monkeypatch.setenv(name, value)


def test_build_defaults() -> None:
    settings = _settings()
    assert settings.BUILD_MAX_REPAIRS == 5
    assert settings.BUILD_MAX_ATTEMPTS == 3
    assert settings.SANDBOX_TIMEOUT_S == 20.0
    assert settings.GRAPH_RECURSION_LIMIT == 30


def test_graph_recursion_limit_can_be_overridden() -> None:
    settings = _settings(GRAPH_RECURSION_LIMIT=42)
    assert settings.GRAPH_RECURSION_LIMIT == 42


@pytest.mark.parametrize("value", [0, -1])
def test_graph_recursion_limit_must_be_positive(value: int) -> None:
    with pytest.raises(ValidationError):
        _settings(GRAPH_RECURSION_LIMIT=value)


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


def test_judger_model_joins_provider_and_model() -> None:
    settings = _settings(API_PROVIDER="openrouter", JUDGER_MODEL="deepseek/v4")
    assert settings.judger_model == "openrouter:deepseek/v4"
    assert settings.judger_model == f"{settings.API_PROVIDER}:{settings.JUDGER_MODEL}"


def test_missing_judger_model_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    # Disable both the real .env file and the environment so the required field
    # has no source at all, then assert every other required field is supplied.
    monkeypatch.delenv("JUDGER_MODEL", raising=False)
    from settings import Settings

    values = {
        "PLANNER_MODEL": "planner/model",
        "GENERAL_MODEL": "general/model",
        "BUILDER_MODEL": "builder/model",
        "API_PROVIDER": "testprovider",
        "API_KEY": "offline-test-key",
    }
    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None, **values)
    assert "JUDGER_MODEL" in str(excinfo.value)


def test_workspace_root_defaults_to_the_current_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Remove the fixture's value and the .env file so the field has no source.
    monkeypatch.delenv("WORKSPACE_ROOT", raising=False)
    from settings import Settings

    settings = Settings(
        _env_file=None,
        PLANNER_MODEL="planner/model",
        GENERAL_MODEL="general/model",
        BUILDER_MODEL="builder/model",
        JUDGER_MODEL="judger/model",
        API_PROVIDER="testprovider",
        API_KEY="offline-test-key",
    )

    assert settings.WORKSPACE_ROOT == "."


def test_workspace_root_property_is_absolute_and_resolved(tmp_path: Path) -> None:
    settings = _settings(WORKSPACE_ROOT=str(tmp_path / "project"))

    assert settings.workspace_root == (tmp_path / "project").resolve()
    assert settings.workspace_root == Path(settings.WORKSPACE_ROOT).resolve()
    assert settings.workspace_root.is_absolute()
