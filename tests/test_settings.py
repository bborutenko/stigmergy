"""Build-relevant settings: defaults, bounds and the derived model id."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

SRC = Path(__file__).resolve().parents[1] / "src"


def _settings(**overrides: object):
    # Import lazily so the test controls the environment before the module-level
    # ``st = Settings()`` runs, and so no real ``.env`` is needed.
    from config.settings import Settings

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
    from config.settings import Settings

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
    from config.settings import Settings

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


def test_db_path_defaults_to_the_hidden_database(monkeypatch: pytest.MonkeyPatch) -> None:
    # Remove any environment value and the .env file so the field's default wins.
    monkeypatch.delenv("DB_PATH", raising=False)
    from config.settings import Settings

    settings = Settings(
        _env_file=None,
        PLANNER_MODEL="planner/model",
        GENERAL_MODEL="general/model",
        BUILDER_MODEL="builder/model",
        JUDGER_MODEL="judger/model",
        API_PROVIDER="testprovider",
        API_KEY="offline-test-key",
    )

    assert settings.DB_PATH == ".stigmergy/stigmergy.db"


def test_db_path_can_be_overridden() -> None:
    settings = _settings(DB_PATH="/tmp/custom.db")
    assert settings.DB_PATH == "/tmp/custom.db"


def test_env_file_is_the_repo_root_env_not_the_process_cwd(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from config.settings import Settings

    repo_root = Path(__file__).resolve().parents[1]
    env_file = Path(Settings.model_config["env_file"])

    assert env_file.is_absolute()
    assert env_file == repo_root / ".env"

    # Moving the process cwd into some other workspace must not change which
    # .env the settings model reads.
    monkeypatch.chdir(tmp_path)
    assert Path(Settings.model_config["env_file"]) == repo_root / ".env"


# ----- application logging settings -----


def test_log_defaults() -> None:
    settings = _settings()

    assert settings.LOG_LEVEL == "INFO"
    assert settings.LOG_MAX_BYTES == 5_000_000
    assert settings.LOG_BACKUP_COUNT == 5


def test_log_settings_can_be_overridden_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # ``_full_env`` supplies every required field; ``_env_file=None`` drops the
    # developer's .env so only the process environment can win here.
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("LOG_MAX_BYTES", "1024")
    monkeypatch.setenv("LOG_BACKUP_COUNT", "2")

    from config.settings import Settings

    settings = Settings(_env_file=None)

    assert settings.LOG_LEVEL == "DEBUG"
    assert settings.LOG_MAX_BYTES == 1024
    assert settings.LOG_BACKUP_COUNT == 2


@pytest.mark.parametrize("value", ["TRACE", "debug", "Info", ""])
def test_log_level_rejects_an_unknown_level(value: str) -> None:
    # The Literal is case-sensitive and exhaustive: only the five stdlib names,
    # upper-case, are accepted. A typo is a settings error, not a silent fallback.
    with pytest.raises(ValidationError):
        _settings(LOG_LEVEL=value)


@pytest.mark.parametrize("value", ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"])
def test_log_level_accepts_the_five_standard_levels(value: str) -> None:
    assert _settings(LOG_LEVEL=value).LOG_LEVEL == value


@pytest.mark.parametrize("value", [0, -1])
def test_log_max_bytes_must_be_positive(value: int) -> None:
    with pytest.raises(ValidationError):
        _settings(LOG_MAX_BYTES=value)


def test_log_max_bytes_accepts_the_smallest_positive_value() -> None:
    assert _settings(LOG_MAX_BYTES=1).LOG_MAX_BYTES == 1


@pytest.mark.parametrize("value", [-1, -100])
def test_log_backup_count_must_be_non_negative(value: int) -> None:
    with pytest.raises(ValidationError):
        _settings(LOG_BACKUP_COUNT=value)


def test_log_backup_count_accepts_zero_for_no_rotation() -> None:
    assert _settings(LOG_BACKUP_COUNT=0).LOG_BACKUP_COUNT == 0


# ----- execution backend / docker settings -----

_DOCKER_ENV_VARS = (
    "STIGMERGY_EXEC_BACKEND",
    "EXEC_BACKEND",
    "STIGMERGY_DOCKER_CONTAINER",
    "DOCKER_CONTAINER",
    "STIGMERGY_DOCKER_WORKDIR",
    "DOCKER_WORKDIR",
    "STIGMERGY_DOCKER_TIMEOUT_S",
    "DOCKER_TIMEOUT_S",
)


def _clear_docker_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _DOCKER_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def _isolated_settings(**overrides: object):
    from config.settings import Settings

    values: dict[str, object] = {
        "PLANNER_MODEL": "planner/model",
        "GENERAL_MODEL": "general/model",
        "BUILDER_MODEL": "builder/model",
        "JUDGER_MODEL": "judger/model",
        "API_PROVIDER": "testprovider",
        "API_KEY": "offline-test-key",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_docker_exec_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_docker_env(monkeypatch)
    settings = _isolated_settings()

    assert settings.EXEC_BACKEND == "local"
    assert settings.DOCKER_CONTAINER == ""
    assert settings.DOCKER_WORKDIR == "/testbed"
    assert settings.DOCKER_TIMEOUT_S == 120


def test_docker_settings_load_from_prefixed_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_docker_env(monkeypatch)
    monkeypatch.setenv("STIGMERGY_EXEC_BACKEND", "docker")
    monkeypatch.setenv("STIGMERGY_DOCKER_CONTAINER", "c1")

    settings = _isolated_settings()

    assert settings.EXEC_BACKEND == "docker"
    assert settings.DOCKER_CONTAINER == "c1"


def test_prefixed_environment_wins_over_unprefixed_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_docker_env(monkeypatch)
    monkeypatch.setenv("STIGMERGY_EXEC_BACKEND", "docker")
    monkeypatch.setenv("EXEC_BACKEND", "local")
    monkeypatch.setenv("STIGMERGY_DOCKER_CONTAINER", "prefixed")
    monkeypatch.setenv("DOCKER_CONTAINER", "unprefixed")

    settings = _isolated_settings()

    assert settings.EXEC_BACKEND == "docker"
    assert settings.DOCKER_CONTAINER == "prefixed"


def test_docker_settings_accept_constructor_keyword_arguments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_docker_env(monkeypatch)

    settings = _isolated_settings(
        EXEC_BACKEND="docker",
        DOCKER_CONTAINER="c2",
        DOCKER_WORKDIR="/work",
        DOCKER_TIMEOUT_S=5,
    )

    assert settings.EXEC_BACKEND == "docker"
    assert settings.DOCKER_CONTAINER == "c2"
    assert settings.DOCKER_WORKDIR == "/work"
    assert settings.DOCKER_TIMEOUT_S == 5


@pytest.mark.parametrize("value", ["", "   ", "\t\n"])
def test_docker_mode_requires_a_non_empty_container(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    _clear_docker_env(monkeypatch)

    with pytest.raises(ValidationError) as excinfo:
        _isolated_settings(EXEC_BACKEND="docker", DOCKER_CONTAINER=value)

    assert "DOCKER_CONTAINER" in str(excinfo.value)


@pytest.mark.parametrize(
    "value", ["relative", "/", "//", "/a/../b", "/a\\b"]
)
def test_docker_mode_rejects_unsafe_workdirs(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    _clear_docker_env(monkeypatch)

    with pytest.raises(ValidationError) as excinfo:
        _isolated_settings(
            EXEC_BACKEND="docker", DOCKER_CONTAINER="c1", DOCKER_WORKDIR=value
        )

    assert "DOCKER_WORKDIR" in str(excinfo.value)


def test_docker_timeout_must_be_at_least_one(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_docker_env(monkeypatch)

    with pytest.raises(ValidationError):
        _isolated_settings(
            EXEC_BACKEND="docker",
            DOCKER_CONTAINER="c1",
            DOCKER_TIMEOUT_S=0,
        )


def test_local_mode_ignores_invalid_docker_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_docker_env(monkeypatch)

    # The docker cross-field checks must only apply when docker is selected.
    settings = _isolated_settings(
        EXEC_BACKEND="local",
        DOCKER_CONTAINER="",
        DOCKER_WORKDIR="relative",
    )

    assert settings.EXEC_BACKEND == "local"
    assert settings.DOCKER_CONTAINER == ""
    assert settings.DOCKER_WORKDIR == "relative"


# ----- model client kwargs -----


def test_api_base_url_defaults_to_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("API_BASE_URL", raising=False)
    settings = _isolated_settings()

    assert settings.API_BASE_URL == ""


def test_model_client_kwargs_without_base_url_has_only_api_key() -> None:
    settings = _settings(API_BASE_URL="")

    kwargs = settings.model_client_kwargs

    assert kwargs == {"api_key": "offline-test-key"}
    assert "base_url" not in kwargs
    assert "default_headers" not in kwargs


def test_model_client_kwargs_with_base_url_adds_endpoint_and_headers() -> None:
    base_url = "https://opencode.ai/inference/go/openai/v1"
    settings = _settings(API_BASE_URL=base_url)

    kwargs = settings.model_client_kwargs

    assert kwargs["api_key"] == "offline-test-key"
    assert kwargs["base_url"] == base_url
    assert set(kwargs) == {"api_key", "base_url", "default_headers"}
    headers = kwargs["default_headers"]
    assert headers["User-Agent"] == "stigmergy/1.0"
    assert re.fullmatch(r"ses_[0-9a-f]{32}", headers["x-opencode-session"])


def test_model_client_kwargs_generates_a_fresh_session_header_per_call() -> None:
    settings = _settings(API_BASE_URL="https://opencode.ai/inference/go/openai/v1")

    first = settings.model_client_kwargs["default_headers"]["x-opencode-session"]
    second = settings.model_client_kwargs["default_headers"]["x-opencode-session"]

    assert re.fullmatch(r"ses_[0-9a-f]{32}", first)
    assert re.fullmatch(r"ses_[0-9a-f]{32}", second)
    assert first != second


def test_importing_config_alone_does_not_import_settings() -> None:
    # ``config`` is the package the settings module moved into. It must stay an
    # inert namespace: a bare interpreter with no API key and no .env can import
    # it, and doing so must not drag in ``config.settings`` (which reads .env).
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(SRC)!r})\n"
        "import config\n"
        "assert 'config.settings' not in sys.modules, "
        "'config imported config.settings'\n"
        "print('ok')\n"
    )
    completed = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
        timeout=30,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "ok"
