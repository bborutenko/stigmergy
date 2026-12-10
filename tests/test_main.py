"""App-level rendering of progress events: status always, chat line sparingly."""

from __future__ import annotations

import asyncio
import logging
import runpy
from typing import Any

import pytest

import main as main_module
from main import STATUS_IDLE, StigmergyApp, parse_args
from textual.widgets import Input
from tui import TUIApp
from tui.app import DEFAULT_PLACEHOLDER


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
    assert statuses[1:] == ["Planning…", "Plan ready"]
    assert lines[-2:] == ["Planning…", "Plan ready"]


def test_a_started_step_updates_the_status_and_writes_a_chat_line() -> None:
    statuses, lines = _drive(
        [{"kind": "node", "name": "Write report", "status": "started", "detail": "1"}]
    )

    assert statuses[-1] == "Running step: Write report"
    assert lines[-1] == "Running step: Write report"


def test_a_finished_step_updates_the_status_without_a_chat_line() -> None:
    statuses, lines = _drive(
        [{"kind": "node", "name": "Write report", "status": "finished", "detail": "1"}]
    )

    assert statuses[-1] == "Step Write report finished"
    # One line per running step; a completed step would only bury the output.
    assert "Step Write report finished" not in lines


def test_a_failed_step_updates_the_status_without_a_chat_line() -> None:
    statuses, lines = _drive(
        [{"kind": "node", "name": "Write report", "status": "failed", "detail": "1"}]
    )

    assert statuses[-1] == "Step Write report failed"
    assert "Step Write report failed" not in lines


def test_malformed_events_still_update_the_status_but_never_join_the_chat() -> None:
    statuses, lines = _drive([{"kind": "mystery"}, {}])

    assert statuses[-2:] == ["Working…", "Working…"]
    assert lines == ["Describe a task and press Enter."]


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
    assert f"Error: working folder not found: {missing}" in captured.err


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
    # Patch the real configuration step: this test only cares about the path.
    configured: list[Any] = []
    monkeypatch.setattr(
        main_module, "configure_logging", lambda path: configured.append(path)
    )

    main_module.main()

    assert started["ran"] is True
    assert started["startup_lines"] == (
        f"Working folder: {workspace.resolve()}",
    )
    assert main_module.os.environ["WORKSPACE_ROOT"] == str(workspace.resolve())
    assert configured == [workspace.resolve()]


# ----- command line: configuring logging only for a valid workspace -----


def test_main_never_configures_logging_for_an_invalid_workspace(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    missing = tmp_path / "missing"
    monkeypatch.setattr(
        main_module.sys, "argv", ["main.py", "--workspace", str(missing)]
    )
    configured: list[Any] = []
    monkeypatch.setattr(
        main_module, "configure_logging", lambda path: configured.append(path)
    )

    class _NeverRuns:
        def __init__(self, *args: Any, **kwargs: Any) -> None:  # pragma: no cover
            raise AssertionError("the TUI must not start for a missing workspace")

    monkeypatch.setattr(main_module, "StigmergyApp", _NeverRuns)

    with pytest.raises(SystemExit) as excinfo:
        main_module.main()

    assert excinfo.value.code == 2
    assert configured == []
    # No side effect on disk either: configure_logging would have created it.
    assert not missing.exists()


def test_main_configures_logging_after_the_workspace_and_before_the_app(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    workspace = tmp_path / "project"
    workspace.mkdir()
    resolved = workspace.resolve()
    monkeypatch.setattr(
        main_module.sys, "argv", ["main.py", "--workspace", str(workspace)]
    )
    order: list[tuple[str, Any]] = []

    def configure(path: Any) -> Any:
        # The environment must already point at the validated workspace.
        order.append(("configure", main_module.os.environ.get("WORKSPACE_ROOT")))
        return resolved / ".stigmergy" / "logs" / "stigmergy.log"

    class _RecordingApp:
        def __init__(self, startup_lines: Any = ()) -> None:
            order.append(("app", ""))

        def run(self) -> None:
            order.append(("run", ""))

    monkeypatch.setattr(main_module, "configure_logging", configure)
    monkeypatch.setattr(main_module, "StigmergyApp", _RecordingApp)

    main_module.main()

    assert order == [
        ("configure", str(resolved)),
        ("app", ""),
        ("run", ""),
    ]


# ----- TUI shell: startup lines precede the hint -----


def test_tui_app_writes_startup_lines_before_the_hint() -> None:
    app = TUIApp(startup_lines=("Working folder: /tmp/project",))
    written: list[str] = []
    app.write_system = lambda text: written.append(text)  # type: ignore[method-assign]

    async def scenario() -> None:
        async with app.run_test():
            pass

    asyncio.run(scenario())

    assert written == [
        "Working folder: /tmp/project",
        "Describe a task and press Enter.",
    ]


# ----- TUI shell: the placeholder the user first sees -----


def test_default_placeholder_is_the_full_english_intro() -> None:
    assert DEFAULT_PLACEHOLDER == (
        "Hi! Describe a task — I'll plan it, build a task graph, run it and review "
        "the result."
    )


def test_set_input_enabled_without_a_placeholder_falls_back_to_the_default() -> None:
    app = TUIApp()

    async def scenario() -> None:
        async with app.run_test():
            prompt = app.query_one("#prompt", Input)
            # Move it away from the default first, so the fallback is what
            # restores it rather than the initial compose value.
            prompt.placeholder = "temporary"
            app.set_input_enabled(True, placeholder=None)
            assert prompt.placeholder == DEFAULT_PLACEHOLDER

    asyncio.run(scenario())


# ----- graph run: what reaches the log, never the prompt or payload -----


class _StreamAgent:
    """A compiled-graph stand-in: an empty stream, or one that fails."""

    def __init__(self, error: BaseException | None = None) -> None:
        self._error = error
        self.payloads: list[Any] = []

    def stream(self, payload: Any, config: Any, stream_mode: Any):
        self.payloads.append(payload)
        if self._error is not None:
            raise self._error
        return iter(())

    def get_state(self, config: Any) -> Any:
        return {}


def _streaming_app(agent: _StreamAgent) -> tuple[StigmergyApp, list[tuple[Any, tuple, dict]]]:
    app = StigmergyApp(agent=agent)
    calls: list[tuple[Any, tuple, dict]] = []
    app.call_from_thread = (  # type: ignore[method-assign]
        lambda fn, *args, **kwargs: calls.append((fn, args, kwargs))
    )
    return app, calls


def _run_stream_body(app: StigmergyApp, text: str, thread_id: str, resume: bool) -> None:
    # The @work decorator wraps the body; call the original synchronously so the
    # test does not need a mounted Textual app or a worker thread.
    StigmergyApp._run_stream.__wrapped__(app, text, thread_id, resume)  # type: ignore[attr-defined]


def test_run_stream_logs_start_and_finish_with_context_but_not_the_text(
    capture_logs,
) -> None:
    app, _calls = _streaming_app(_StreamAgent())

    with capture_logs("stigmergy.main") as records:
        _run_stream_body(app, "secret prompt text", "thread-1", False)

    assert [record.levelno for record in records] == [logging.INFO, logging.INFO]
    assert [record.getMessage() for record in records] == [
        "run started thread_id=thread-1 resume=False",
        "run finished thread_id=thread-1 resume=False",
    ]
    assert [record.run_id for record in records] == ["thread-1", "thread-1"]
    assert all("secret prompt text" not in record.getMessage() for record in records)


def test_run_stream_logs_resume_without_the_answer_text(capture_logs) -> None:
    app, _calls = _streaming_app(_StreamAgent())

    with capture_logs("stigmergy.main") as records:
        _run_stream_body(app, "the secret answer", "thread-2", True)

    assert [record.getMessage() for record in records] == [
        "run started thread_id=thread-2 resume=True",
        "run finished thread_id=thread-2 resume=True",
    ]
    assert all("the secret answer" not in record.getMessage() for record in records)


def test_run_stream_logs_one_exception_and_preserves_the_ui_error(capture_logs) -> None:
    app, calls = _streaming_app(_StreamAgent(RuntimeError("secret boom")))

    with capture_logs("stigmergy.main") as records:
        _run_stream_body(app, "secret prompt", "thread-3", False)

    errors = [record for record in records if record.levelno >= logging.ERROR]
    (error,) = errors
    assert error.getMessage() == "run failed thread_id=thread-3"
    assert error.exc_info is not None
    assert error.run_id == "thread-3"
    assert "secret prompt" not in error.getMessage()
    # The UI still gets its short message and a finished-with-no-question call.
    assert calls[0][0] == app.write_error
    assert calls[0][1] == ("RuntimeError: secret boom",)
    assert calls[1][0] == app._run_finished
    assert calls[1][1] == (None,)


def test_pending_question_logs_one_exception_and_returns_none(capture_logs) -> None:
    class _BrokenAgent:
        def get_state(self, config: Any) -> Any:
            raise RuntimeError("inspection secret")

    app = StigmergyApp(agent=_BrokenAgent())
    config = {"configurable": {"thread_id": "thread-9", "secret": "do-not-log-me"}}

    with capture_logs("stigmergy.main") as records:
        result = app._pending_question(config)

    assert result is None
    (record,) = records
    assert record.levelno == logging.ERROR
    assert record.getMessage() == "interrupt inspection failed thread_id=thread-9"
    assert record.exc_info is not None
    assert record.run_id == "thread-9"
    assert "do-not-log-me" not in record.getMessage()


def test_main_logger_name_is_stable_and_independent_of_module_name() -> None:
    assert main_module.logger.name == "stigmergy.main"

    # Execute the module without its ``__main__`` guard: the logger is named with
    # a literal, so the import name must not change it and main() must not run.
    namespace = runpy.run_path(main_module.__file__, run_name="stigmergy_probe")

    assert namespace["logger"].name == "stigmergy.main"
