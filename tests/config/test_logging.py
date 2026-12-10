"""Application logging: one silent namespace, one owned rotating file per run.

The logger disables propagation, so ``caplog`` (root-based) never sees these
records. Each test therefore attaches a collecting handler to the specific
``stigmergy`` logger — or runs a bare interpreter when the check is about import
state and process-global logging configuration.
"""

from __future__ import annotations

import io
import logging
import re
import subprocess
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pytest

from config.logging import configure_logging, get_logger

SRC = Path(__file__).resolve().parents[2] / "src"
_OWNED = "_stigmergy_owned"
_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{4}")
_LOG_DIR = Path(".stigmergy") / "logs" / "stigmergy.log"


# ----- helpers and fixtures -----


def _run_isolated(code: str, *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        env=env or {"PATH": "/usr/bin:/bin"},
        timeout=60,
    )


def _settings():
    from config.settings import st

    return st


@pytest.fixture(autouse=True)
def _known_log_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the settings the logger reads, independent of any developer .env."""
    st = _settings()
    monkeypatch.setattr(st, "LOG_LEVEL", "INFO")
    monkeypatch.setattr(st, "LOG_MAX_BYTES", 5_000_000)
    monkeypatch.setattr(st, "LOG_BACKUP_COUNT", 5)


@pytest.fixture
def isolated_logger():
    """Restore the process-global ``stigmergy`` logger around one test."""
    logger = logging.getLogger("stigmergy")
    saved_handlers = list(logger.handlers)
    saved_level = logger.level
    saved_propagate = logger.propagate
    try:
        yield logger
    finally:
        for handler in list(logger.handlers):
            if handler not in saved_handlers:
                logger.removeHandler(handler)
                handler.close()
        logger.handlers[:] = saved_handlers
        logger.setLevel(saved_level)
        logger.propagate = saved_propagate


def _owned_handlers(logger: logging.Logger) -> list[logging.Handler]:
    return [handler for handler in logger.handlers if getattr(handler, _OWNED, False)]


def _app_handlers(logger: logging.Logger) -> list[logging.Handler]:
    """The handlers that belong to the application, not to pytest's log capture.

    pytest attaches a live-null and a log-file handler to every logger that
    disables propagation, so those must not be mistaken for production handlers.
    """
    return [
        handler
        for handler in logger.handlers
        if not type(handler).__module__.startswith("_pytest")
    ]


def _flush(logger: logging.Logger) -> None:
    for handler in logger.handlers:
        handler.flush()


# ----- get_logger: the namespace and no double prefix -----


def test_get_logger_prefixes_a_plain_module_name() -> None:
    assert get_logger("graph.static").name == "stigmergy.graph.static"


def test_get_logger_does_not_double_prefix_an_already_namespaced_name() -> None:
    assert get_logger("stigmergy.graph.static").name == "stigmergy.graph.static"
    assert get_logger("stigmergy").name == "stigmergy"


def test_get_logger_keeps_a_relative_name_under_the_namespace() -> None:
    assert get_logger(".builder.run").name == "stigmergy.builder.run"


# ----- importing the module is quiet and needs no settings -----


def test_importing_config_logging_does_not_import_settings() -> None:
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(SRC)!r})\n"
        "import config.logging\n"
        "assert 'config.settings' not in sys.modules, 'settings was imported'\n"
        "print('ok')\n"
    )

    result = _run_isolated(code)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_importing_config_logging_preconfigures_a_silent_logger() -> None:
    code = (
        "import logging\n"
        "import sys\n"
        f"sys.path.insert(0, {str(SRC)!r})\n"
        "import config.logging\n"
        "logger = logging.getLogger('stigmergy')\n"
        "assert logger.propagate is False\n"
        "assert any(isinstance(h, logging.NullHandler) for h in logger.handlers)\n"
        "probe = logging.getLogger('stigmergy.probe')\n"
        "probe.error('must not reach a terminal')\n"
        "try:\n"
        "    raise RuntimeError('must not reach a terminal either')\n"
        "except RuntimeError:\n"
        "    probe.exception('boom')\n"
        "print('ok')\n"
    )

    result = _run_isolated(code)

    assert result.returncode == 0, result.stderr
    # Nothing but the explicit marker: no error/exception line on either stream.
    assert result.stdout.strip() == "ok"
    assert result.stderr == ""


# ----- the file, its parents and its encoding -----


def test_configure_logging_creates_the_log_file_and_every_parent(
    tmp_path: Path, isolated_logger: logging.Logger
) -> None:
    workspace = tmp_path / "deep" / "project"

    path = configure_logging(workspace)

    assert path == (workspace / _LOG_DIR).resolve()
    assert path.is_file()
    assert path.parent.is_dir()


def test_configure_logging_writes_utf8(
    tmp_path: Path, isolated_logger: logging.Logger
) -> None:
    path = configure_logging(tmp_path)

    logging.getLogger("stigmergy.probe").info("привет мир ✓")
    _flush(isolated_logger)

    # Decoding as UTF-8 must round-trip the non-ASCII message.
    assert "привет мир ✓" in path.read_text(encoding="utf-8")


# ----- the formatter fields -----


def test_configure_logging_uses_the_documented_line_format(
    tmp_path: Path, isolated_logger: logging.Logger
) -> None:
    path = configure_logging(tmp_path)

    logging.getLogger("stigmergy.probe").info("hello world")
    _flush(isolated_logger)

    (line,) = path.read_text(encoding="utf-8").splitlines()
    timestamp, level, name, thread, context, message = line.split(" | ", 5)
    assert _TIMESTAMP.fullmatch(timestamp)
    assert level == "INFO"
    assert name == "stigmergy.probe"
    assert thread == threading.current_thread().name
    assert context == "run=- attempt=-"
    assert message == "hello world"


def test_configure_logging_keeps_pipes_inside_the_message_field(
    tmp_path: Path, isolated_logger: logging.Logger
) -> None:
    path = configure_logging(tmp_path)

    logging.getLogger("stigmergy.probe").info("left | right | tail")
    _flush(isolated_logger)

    (line,) = path.read_text(encoding="utf-8").splitlines()
    fields = line.split(" | ", 5)
    assert len(fields) == 6
    assert fields[5] == "left | right | tail"



def test_configure_logging_renders_explicit_run_id_and_attempt(
    tmp_path: Path, isolated_logger: logging.Logger
) -> None:
    path = configure_logging(tmp_path)

    logging.getLogger("stigmergy.probe").info(
        "context", extra={"run_id": "run-7", "attempt": 3}
    )
    _flush(isolated_logger)

    (line,) = path.read_text(encoding="utf-8").splitlines()
    assert line.split(" | ", 5)[4] == "run=run-7 attempt=3"


# ----- settings reach the logger and the handler -----


@pytest.mark.parametrize(
    ("level", "levelno", "below", "at"),
    [
        ("WARNING", logging.WARNING, ("info", "hidden", False), ("warning", "shown", True)),
        ("DEBUG", logging.DEBUG, ("debug", "debugged", True), ("info", "informed", True)),
    ],
)
def test_configure_logging_honors_the_configured_level(
    tmp_path: Path,
    isolated_logger: logging.Logger,
    monkeypatch: pytest.MonkeyPatch,
    level: str,
    levelno: int,
    below: tuple[str, str, bool],
    at: tuple[str, str, bool],
) -> None:
    monkeypatch.setattr(_settings(), "LOG_LEVEL", level)

    path = configure_logging(tmp_path)
    below_method, below_text, below_visible = below
    at_method, at_text, at_visible = at
    getattr(isolated_logger, below_method)(below_text)
    getattr(isolated_logger, at_method)(at_text)
    _flush(isolated_logger)

    assert isolated_logger.level == levelno
    text = path.read_text(encoding="utf-8")
    assert (below_text in text) is below_visible
    assert (at_text in text) is at_visible


def test_configure_logging_is_silent_on_stdout_and_stderr(
    tmp_path: Path,
    isolated_logger: logging.Logger,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = configure_logging(tmp_path)

    logging.getLogger("stigmergy.probe").info("file only")
    _flush(isolated_logger)

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
    assert "file only" in path.read_text(encoding="utf-8")


def test_configure_logging_passes_the_rotation_bounds_to_the_handler(
    tmp_path: Path,
    isolated_logger: logging.Logger,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_settings(), "LOG_MAX_BYTES", 12_345)
    monkeypatch.setattr(_settings(), "LOG_BACKUP_COUNT", 4)

    configure_logging(tmp_path)

    (handler,) = _owned_handlers(isolated_logger)
    assert isinstance(handler, RotatingFileHandler)
    assert handler.maxBytes == 12_345
    assert handler.backupCount == 4


def test_configure_logging_actually_rotates_at_the_byte_limit(
    tmp_path: Path,
    isolated_logger: logging.Logger,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_settings(), "LOG_MAX_BYTES", 256)
    monkeypatch.setattr(_settings(), "LOG_BACKUP_COUNT", 2)

    path = configure_logging(tmp_path)
    for _ in range(40):
        isolated_logger.info("%s", "x" * 40)
    _flush(isolated_logger)

    assert path.is_file()
    assert path.with_name(path.name + ".1").is_file()
    assert path.with_name(path.name + ".2").is_file()
    # backupCount=2 keeps the base file and two backups, never a third.
    assert not path.with_name(path.name + ".3").exists()


# ----- owned-handler lifecycle -----


def test_repeated_configuration_keeps_one_owned_rotating_handler(
    tmp_path: Path, isolated_logger: logging.Logger
) -> None:
    configure_logging(tmp_path)
    configure_logging(tmp_path)

    owned = _owned_handlers(isolated_logger)
    assert len(owned) == 1
    assert isinstance(owned[0], RotatingFileHandler)
    # The pre-configuration NullHandler is not owned and must survive. Pytest's
    # own capture handlers are excluded: it attaches them to non-propagating
    # loggers for the duration of the test.
    assert sum(
        isinstance(handler, logging.NullHandler) for handler in _app_handlers(isolated_logger)
    ) == 1
    assert len(_app_handlers(isolated_logger)) == 2


def test_switching_workspace_closes_the_old_owned_handler_and_creates_a_new_file(
    tmp_path: Path, isolated_logger: logging.Logger
) -> None:
    first = configure_logging(tmp_path / "first")
    (old_handler,) = _owned_handlers(isolated_logger)
    assert old_handler.baseFilename == str(first)

    second = configure_logging(tmp_path / "second")

    assert second == (tmp_path / "second" / _LOG_DIR).resolve()
    assert second.is_file()
    assert old_handler not in isolated_logger.handlers
    assert old_handler.stream is None  # closed by _remove_owned_handlers
    (new_handler,) = _owned_handlers(isolated_logger)
    assert new_handler.baseFilename == str(second)


def test_reconfiguration_preserves_a_foreign_handler_and_the_null_handler(
    tmp_path: Path, isolated_logger: logging.Logger
) -> None:
    foreign = logging.StreamHandler(io.StringIO())
    isolated_logger.addHandler(foreign)

    configure_logging(tmp_path / "first")
    configure_logging(tmp_path / "second")

    assert foreign in isolated_logger.handlers
    assert any(
        isinstance(handler, logging.NullHandler) for handler in _app_handlers(isolated_logger)
    )


def test_configure_logging_never_touches_the_root_logger_or_adds_a_console_handler(
    tmp_path: Path, isolated_logger: logging.Logger
) -> None:
    root = logging.getLogger()
    handlers_before = list(root.handlers)
    level_before = root.level

    configure_logging(tmp_path)

    assert list(root.handlers) == handlers_before
    assert root.level == level_before
    # Only the inert NullHandler and the owned file handler: no bare stream.
    assert all(
        isinstance(handler, (logging.NullHandler, RotatingFileHandler))
        for handler in _app_handlers(isolated_logger)
    )
