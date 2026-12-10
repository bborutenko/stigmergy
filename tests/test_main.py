"""App-level rendering of progress events: status always, chat line sparingly."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

import main as main_module
from main import STATUS_IDLE, StigmergyApp, parse_args
from tui import TUIApp


def _app_with_recorders() -> tuple[StigmergyApp, list[str], list[str]]:
    app = StigmergyApp(agent=object())
    statuses: list[str] = []
    lines: list[str] = []
    app.set_status = lambda text: statuses.append(text)  # type: ignore[method-assign]
    app.write_system = lambda text: lines.append(text)  # type: ignore[method-assign]
    return app, statuses, lines


def _drive(events: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    app, statuses, lines = _app_with_recorders()

    async def scenario() -> None:
        async with app.run_test():
            for event in events:
                app._show_progress(event)

    asyncio.run(scenario())
    return statuses, lines


def test_phase_events_update_the_status_and_write_a_chat_line() -> None:
    statuses, lines = _drive(
        [
            {"kind": "phase", "name": "plan", "status": "started", "detail": "attempt 1"},
            {"kind": "phase", "name": "plan", "status": "finished", "detail": ""},
        ]
    )

    # on_mount sets the idle status before the events arrive.
    assert statuses[0] == STATUS_IDLE
    assert statuses[1:] == ["Планирую…", "План готов"]
    assert lines[-2:] == ["Планирую…", "План готов"]


def test_a_started_step_updates_the_status_and_writes_a_chat_line() -> None:
    statuses, lines = _drive(
        [{"kind": "node", "name": "Написать отчёт", "status": "started", "detail": "1"}]
    )

    assert statuses[-1] == "Выполняю шаг: Написать отчёт"
    assert lines[-1] == "Выполняю шаг: Написать отчёт"


def test_a_finished_step_updates_the_status_without_a_chat_line() -> None:
    statuses, lines = _drive(
        [{"kind": "node", "name": "Написать отчёт", "status": "finished", "detail": "1"}]
    )

    assert statuses[-1] == "Шаг Написать отчёт завершён"
    # One line per running step; a completed step would only bury the output.
    assert "Шаг Написать отчёт завершён" not in lines


def test_a_failed_step_updates_the_status_without_a_chat_line() -> None:
    statuses, lines = _drive(
        [{"kind": "node", "name": "Написать отчёт", "status": "failed", "detail": "1"}]
    )

    assert statuses[-1] == "Шаг Написать отчёт не удался"
    assert "Шаг Написать отчёт не удался" not in lines


def test_malformed_events_still_update_the_status_but_never_join_the_chat() -> None:
    statuses, lines = _drive([{"kind": "mystery"}, {}])

    assert statuses[-2:] == ["Работаю…", "Работаю…"]
    assert lines == ["Опиши задачу и нажми Enter."]


def test_consume_custom_ignores_anything_that_is_not_a_dict() -> None:
    app, _statuses, _lines = _app_with_recorders()

    async def scenario() -> None:
        async with app.run_test():
            for payload in (None, [], "phase", 7):
                app._consume_custom(payload, writer=object())

    asyncio.run(scenario())


# ----- command line: selecting the workspace -----


def test_parse_args_takes_an_explicit_workspace() -> None:
    assert parse_args(["--workspace", "/tmp"]).workspace == "/tmp"


def test_parse_args_defaults_to_workspace_root_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WORKSPACE_ROOT", "/srv/project")

    assert parse_args([]).workspace == "/srv/project"


def test_parse_args_falls_back_to_the_current_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("WORKSPACE_ROOT", raising=False)

    assert parse_args([]).workspace == "."


def test_main_exits_two_when_the_workspace_does_not_exist(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "not-here"
    monkeypatch.setattr(
        main_module.sys, "argv", ["main.py", "--workspace", str(missing)]
    )

    class _NeverRuns:
        def __init__(self, *args: Any, **kwargs: Any) -> None:  # pragma: no cover
            raise AssertionError("the TUI must not start for a missing workspace")

    monkeypatch.setattr(main_module, "StigmergyApp", _NeverRuns)

    with pytest.raises(SystemExit) as excinfo:
        main_module.main()

    assert excinfo.value.code == 2
    captured = capsys.readouterr()
    assert f"Ошибка: рабочая папка не найдена: {missing}" in captured.err


def test_main_points_the_run_at_the_resolved_workspace(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    workspace = tmp_path / "project"
    workspace.mkdir()
    monkeypatch.setattr(
        main_module.sys, "argv", ["main.py", "--workspace", str(workspace)]
    )
    started: dict[str, Any] = {}

    class _RecordingApp:
        def __init__(self, startup_lines: Any = ()) -> None:
            started["startup_lines"] = tuple(startup_lines)

        def run(self) -> None:
            started["ran"] = True

    monkeypatch.setattr(main_module, "StigmergyApp", _RecordingApp)

    main_module.main()

    assert started["ran"] is True
    assert started["startup_lines"] == (
        f"Рабочая папка: {workspace.resolve()}",
    )
    assert main_module.os.environ["WORKSPACE_ROOT"] == str(workspace.resolve())


# ----- TUI shell: startup lines precede the hint -----


def test_tui_app_writes_startup_lines_before_the_hint() -> None:
    app = TUIApp(startup_lines=("Рабочая папка: /tmp/project",))
    written: list[str] = []
    app.write_system = lambda text: written.append(text)  # type: ignore[method-assign]

    async def scenario() -> None:
        async with app.run_test():
            pass

    asyncio.run(scenario())

    assert written == [
        "Рабочая папка: /tmp/project",
        "Опиши задачу и нажми Enter.",
    ]
