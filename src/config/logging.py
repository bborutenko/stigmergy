"""Application logging: one rotating file per workspace, never stderr.

The whole application logs under a single ``stigmergy`` logger. Importing this
module has no side effects beyond giving that logger a :class:`logging.NullHandler`
and turning propagation off, so a library or module that is imported before the
CLI has configured anything writes nowhere instead of falling through to
``logging.lastResort`` on stderr. The root logger is never touched, and no
stream handler is ever installed.

:func:`configure_logging` is the only thing that writes: it lazily reads the
application settings (so importing this module needs no ``.env`` or API key),
opens ``<workspace>/.stigmergy/logs/stigmergy.log`` through a
:class:`~logging.handlers.RotatingFileHandler`, and marks that handler as owned
so a later reconfiguration can replace it without disturbing a handler someone
else added.
"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

_NAMESPACE = "stigmergy"
_LOG_DIR = Path(".stigmergy") / "logs"
_LOG_FILE = "stigmergy.log"

# timestamp | level | logger | thread | run/attempt context | message
_FORMAT = (
    "%(asctime)s | %(levelname)s | %(name)s | %(threadName)s | "
    "run=%(run_id)s attempt=%(attempt)s | %(message)s"
)
_DATE_FORMAT = "%Y-%m-%dT%H:%M:%S%z"

# The attribute that marks a handler this module created, so reconfiguration can
# remove only its own handlers and leave foreign ones in place.
_OWNED_ATTR = "_stigmergy_owned"


def get_logger(name: str) -> logging.Logger:
    """Return the logger for ``name`` inside the ``stigmergy`` namespace.

    ``graph.static`` becomes ``stigmergy.graph.static`` and a name that already
    starts with ``stigmergy`` is returned unchanged, so adding the prefix never
    produces ``stigmergy.stigmergy``.
    """
    if name == _NAMESPACE or name.startswith(_NAMESPACE + "."):
        return logging.getLogger(name)
    if name.startswith("."):
        return logging.getLogger(_NAMESPACE + name)
    return logging.getLogger(f"{_NAMESPACE}.{name}")


class _ContextDefaults(logging.Filter):
    """Supply ``run_id`` and ``attempt`` for a record that carries neither.

    The file formatter renders both fields; a record logged without
    ``extra={"run_id": ..., "attempt": ...}`` would otherwise raise a formatting
    error. A missing value renders as ``-``.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "run_id"):
            record.run_id = "-"
        if not hasattr(record, "attempt"):
            record.attempt = "-"
        return True


def configure_logging(workspace_root: Path) -> Path:
    """Point the ``stigmergy`` logger at the workspace's rotating log file.

    Creates ``<workspace>/.stigmergy/logs/stigmergy.log`` and its parents, reads
    the level and rotation bounds from the application settings, and returns the
    log file path. Calling it again (for the same or another workspace) removes
    and closes only the file handlers this function created before installing a
    fresh one, so the handler count stays stable and foreign handlers survive.
    """
    # Imported here, not at module scope: importing ``config.settings`` reads
    # ``.env`` and requires the model credentials, and importing this logging
    # module (in a library or a test) must not.
    from config.settings import st

    log_path = Path(workspace_root).expanduser().resolve() / _LOG_DIR / _LOG_FILE
    log_path.parent.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger(_NAMESPACE)
    _remove_owned_handlers(logger)

    handler = RotatingFileHandler(
        log_path,
        maxBytes=st.LOG_MAX_BYTES,
        backupCount=st.LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    handler.setFormatter(_file_formatter())
    handler.addFilter(_ContextDefaults())
    setattr(handler, _OWNED_ATTR, True)
    logger.addHandler(handler)

    logger.setLevel(getattr(logging, st.LOG_LEVEL))
    logger.propagate = False
    return log_path


def _file_formatter() -> logging.Formatter:
    """The one formatter every log file record uses."""
    return logging.Formatter(_FORMAT, datefmt=_DATE_FORMAT)


def _remove_owned_handlers(logger: logging.Logger) -> None:
    """Remove and close the handlers :func:`configure_logging` installed.

    Only handlers marked owned are touched: the pre-configuration
    :class:`logging.NullHandler` and any handler another component attached stay
    in place.
    """
    for handler in list(logger.handlers):
        if getattr(handler, _OWNED_ATTR, False):
            logger.removeHandler(handler)
            handler.close()


def _install_null_handler(logger: logging.Logger) -> None:
    """Silence the logger before configuration without ever writing to stderr."""
    if not any(isinstance(handler, logging.NullHandler) for handler in logger.handlers):
        logger.addHandler(logging.NullHandler())


_base_logger = logging.getLogger(_NAMESPACE)
_base_logger.propagate = False
_install_null_handler(_base_logger)
