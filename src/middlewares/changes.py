"""Change middleware: record a unified diff for every workspace mutation."""

from __future__ import annotations

import logging
import os
import threading
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from langchain.agents.middleware import AgentMiddleware, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.types import Command

from workspace import ChangeRecord, build_change_record

from .paths import _LocalPathMixin, _validate
from .results import _result_is_success

# Tools whose successful call changes the workspace.
MUTATING_TOOLS = frozenset({"write_file", "edit_file", "delete"})

logger = logging.getLogger(__name__)

_locks_guard = threading.Lock()
_path_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)


def _path_lock(path: str) -> threading.Lock:
    with _locks_guard:
        return _path_locks[path]


def _capture_content(path: Path) -> tuple[bool, str | bytes | None]:
    """Read the file for change capture without ever raising.

    Returns ``(ok, content)``. ``ok=False`` means the capture itself failed
    and the caller must skip recording rather than invent a change. ``ok=True``
    with ``None`` means the file did not exist on that side.
    """
    try:
        if not path.exists():
            return True, None
        data = path.read_bytes()
    except OSError:
        return False, None
    if b"\x00" in data:
        return True, data
    try:
        return True, data.decode("utf-8")
    except UnicodeDecodeError:
        return True, data


def _capture_directory(root: Path) -> tuple[bool, dict[str, str | bytes]]:
    """Snapshot every regular file under a directory before a recursive delete."""
    try:
        entries: dict[str, str | bytes] = {}
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames.sort()
            filenames.sort()
            base = Path(dirpath)
            for filename in filenames:
                full = base / filename
                if full.is_symlink():
                    continue
                ok, content = _capture_content(full)
                if not ok:
                    return False, {}
                if content is not None:
                    entries[full.relative_to(root).as_posix()] = content
        return True, entries
    except OSError:
        return False, {}


class ChangeMiddleware(_LocalPathMixin, AgentMiddleware):
    """Record a unified diff for every successful workspace file mutation.

    A recursive ``delete`` of a directory records one deletion per regular file
    that was under it, using the same diff format as single-file deletes.
    Empty directories and symlinks have no file-content diff and are not
    recorded.
    """

    def wrap_tool_call(self, request: ToolCallRequest, handler: Callable[[ToolCallRequest], Any]) -> Any:
        name = request.tool_call.get("name")
        if name not in MUTATING_TOOLS:
            return handler(request)
        args = request.tool_call.get("args") or {}
        if not isinstance(args, Mapping):
            return handler(request)
        file_path = args.get("file_path")
        validated = _validate(file_path)
        if validated is None:
            return handler(request)
        local = self._local_path(validated)
        if local is None:
            return handler(request)

        with _path_lock(validated):
            is_directory_delete = (
                name == "delete" and local.is_dir() and not local.is_symlink()
            )
            if is_directory_delete:
                try:
                    before_ok, tree = _capture_directory(local)
                except Exception:  # noqa: BLE001 - capture must never block the tool
                    logger.warning(
                        "change capture before %s failed", validated, exc_info=True
                    )
                    before_ok, tree = False, {}
                result = handler(request)
                if not _result_is_success(result) or not before_ok:
                    return result
                records = []
                for relative, content in tree.items():
                    record_path = f"{validated.rstrip('/')}/{relative}"
                    try:
                        record = build_change_record(
                            record_path, content, None, tool=str(name)
                        )
                    except Exception:  # noqa: BLE001 - diff must not block tool
                        logger.warning(
                            "change record for %s failed", record_path, exc_info=True
                        )
                        continue
                    if record is not None:
                        records.append(record)
                if not records:
                    return result
                return _attach_changes(result, records)

            try:
                before_ok, before = _capture_content(local)
            except Exception:  # noqa: BLE001 - capture must never block the tool
                logger.warning("change capture before %s failed", validated, exc_info=True)
                before_ok, before = False, None
            result = handler(request)
            if not _result_is_success(result):
                return result
            if not before_ok:
                return result
            try:
                after_ok, after = _capture_content(local)
            except Exception:  # noqa: BLE001 - capture must never block the tool
                logger.warning("change capture after %s failed", validated, exc_info=True)
                after_ok, after = False, None
            if not after_ok:
                return result
            try:
                record = build_change_record(
                    validated, before, after, tool=str(name)
                )
            except Exception:  # noqa: BLE001 - diff failure must not block the tool
                logger.warning("change record for %s failed", validated, exc_info=True)
                record = None
        if record is None:
            return result
        return _attach_changes(result, [record])


def _attach_changes(result: Any, records: list[ChangeRecord]) -> Any:
    if isinstance(result, ToolMessage):
        return Command(update={"messages": [result], "changes": records})
    if isinstance(result, Command):
        update = dict(result.update) if isinstance(result.update, Mapping) else {}
        existing = update.get("changes")
        if isinstance(existing, list):
            update["changes"] = [*existing, *records]
        else:
            update["changes"] = list(records)
        return replace(result, update=update)
    # A handler that returned something unexpected: do not alter its contract.
    return result
