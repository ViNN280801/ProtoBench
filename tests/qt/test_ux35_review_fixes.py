"""UX35 review fixes: transactional Cancel, prompt counts, factory None, status honesty."""

from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QWidget
from pytestqt.qtbot import QtBot

from protobench.application.photometer_example import (
    example_file_paths,
    photometer_program_model,
)
from protobench.application.protocol_editor import Row
from protobench.application.settings.app_keys import CONFIRM_EXIT
from protobench.domain.model.experiment import StepKind
from protobench.domain.program.runner import RunOutcome, RunState
from protobench.domain.simulator.world_protocol import PH_PROTOCOL_ID
from protobench.domain.transport import ChannelState
from protobench.domain.validation import Issue, Level
from protobench.infrastructure.photometer_example_server import PhotometerExampleServer
from protobench.presentation import messages
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow

pytestmark = pytest.mark.qt


class _Asks:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, answers: list[int]) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, tuple[str, ...]]] = []

        def fake_ask(
            parent: QWidget | None,
            title: str,
            text: str,
            buttons: Any,
            default: int = 0,
            details: str = "",
        ) -> int:
            self.calls.append((text, tuple(label for label, _ in buttons)))
            if self.answers:
                return self.answers.pop(0)
            raise AssertionError("unexpected modal prompt")

        def no_dialog(*args: object, **kwargs: object) -> tuple[str, str]:
            raise AssertionError("unexpected file dialog")

        monkeypatch.setattr(messages, "ask", fake_ask)
        monkeypatch.setattr(QFileDialog, "getSaveFileName", no_dialog)
        monkeypatch.setattr(QFileDialog, "getOpenFileName", no_dialog)


@pytest.fixture
def excepthook_capture(monkeypatch: pytest.MonkeyPatch) -> list[BaseException]:
    errors: list[BaseException] = []

    def hook(exc_type: type[BaseException], exc: BaseException, tb: object) -> None:
        errors.append(exc)

    monkeypatch.setattr(sys, "excepthook", hook)
    return errors


def _make_window(qtbot: QtBot, ctx: UiContext, lang: str = "en") -> MainWindow:
    ctx.settings.set(CONFIRM_EXIT, False)
    ctx.translator.set_language(lang)
    window = MainWindow(ctx)
    qtbot.addWidget(window)
    window.show()
    QApplication.processEvents()
    return window


def _server_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "ux35-photometer-server" and t.is_alive()]


def _is_modified(editor: Any) -> bool:
    return bool(editor.document.modified)


def _wait_open(qtbot: QtBot, channel: Any) -> None:
    qtbot.waitUntil(lambda: channel.state is ChannelState.OPEN, timeout=5000)


def _wait_closed(qtbot: QtBot, channel: Any) -> None:
    qtbot.waitUntil(
        lambda: channel.state in (ChannelState.CLOSED, ChannelState.FAILED),
        timeout=3000,
    )


def _teardown(qtbot: QtBot, window: MainWindow) -> None:
    for tab in list(window._tab_of.values()):
        channel = tab.panel.channel
        if channel is not None and channel.state not in (
            ChannelState.CLOSED,
            ChannelState.FAILED,
        ):
            channel.close()
            _wait_closed(qtbot, channel)
    window.shutdown()
    window.close()


def test_dirty_program_cancel_touches_nothing(
    qtbot: QtBot,
    ui_ctx: UiContext,
    monkeypatch: pytest.MonkeyPatch,
    excepthook_capture: list[BaseException],
) -> None:
    window = _make_window(qtbot, ui_ctx)
    try:
        tab = window.tab_for(window.sessions.sessions[0])
        tab.programs.add_step_of_kind(StepKind.WAIT)
        assert _is_modified(tab.programs.editor)
        before_model = tab.programs.editor.model
        before_proto = tab.protocol.draft.tree()
        before_proto_name = tab.protocol.filename
        asks = _Asks(monkeypatch, [1, 1])

        statuses: list[Issue] = []
        tab.panel.status_requested.connect(statuses.append)
        before_threads = len(_server_threads())

        assert tab.open_photometer_example() is False
        tab.example_button.click()
        assert len(asks.calls) == 2
        assert len(_server_threads()) == before_threads
        assert tab._example_server is None
        assert tab.programs.editor.model == before_model
        assert _is_modified(tab.programs.editor)
        assert tab.protocol.draft.tree() == before_proto
        assert tab.protocol.filename == before_proto_name
        assert ui_ctx.connection_files.list_profiles() == ([], 0)
        proto_path, prog_path = example_file_paths(ui_ctx.settings_path)
        assert not proto_path.exists() and not prog_path.exists()
        assert statuses == []
        assert tab.example_status_message == ""
        assert excepthook_capture == []
    finally:
        _teardown(qtbot, window)


def test_dirty_protocol_cancel_touches_nothing(
    qtbot: QtBot,
    ui_ctx: UiContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    window = _make_window(qtbot, ui_ctx)
    try:
        tab = window.tab_for(window.sessions.sessions[0])
        tab.protocol.change(Row(), "protocol.name", "USER_SENTINEL_PROTO")
        assert tab.protocol.draft.name == "USER_SENTINEL_PROTO"
        assert tab.protocol.dirty
        before_tree = tab.protocol.draft.tree()
        asks = _Asks(monkeypatch, [1])

        statuses: list[Issue] = []
        tab.panel.status_requested.connect(statuses.append)

        assert tab.open_photometer_example() is False
        assert len(asks.calls) == 1
        assert tab.protocol.draft.tree() == before_tree
        assert tab.protocol.dirty
        assert tab._example_server is None
        assert tab.programs.editor.path is None
        assert ui_ctx.connection_files.list_profiles() == ([], 0)
        proto_path, prog_path = example_file_paths(ui_ctx.settings_path)
        assert not proto_path.exists() and not prog_path.exists()
        assert statuses == []
        assert tab.example_status_message == ""
    finally:
        _teardown(qtbot, window)


def test_dirty_program_save_choice_saves_and_prompts_once(
    qtbot: QtBot,
    ui_ctx: UiContext,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    window = _make_window(qtbot, ui_ctx)
    try:
        tab = window.tab_for(window.sessions.sessions[0])
        codec_factory = ui_ctx.experiment_codec_factory
        assert codec_factory is not None
        codec = codec_factory()
        files = ui_ctx.experiment_files
        assert files is not None
        user_path = tmp_path / "user_program.json"
        base_model = photometer_program_model("User original", ui_ctx.version)
        files.save(codec.from_model(base_model), user_path)
        tab.programs.set_file_services(codec, files)
        assert tab.programs.open_from_path(user_path) is True

        step_id = tab.programs.add_step_of_kind(StepKind.WAIT)
        assert step_id is not None and tab.programs.editor.document.modified
        dirty_model = tab.programs.editor.model

        asks = _Asks(monkeypatch, [2])
        assert tab.open_photometer_example() is True
        assert len(asks.calls) == 1
        assert asks.answers == []

        saved_model = files.read(user_path).experiment
        assert saved_model == dirty_model
        assert not _is_modified(tab.programs.editor)
        proto_path, prog_path = example_file_paths(ui_ctx.settings_path)
        assert tab.programs.editor.path == prog_path
        assert tab.protocol.filename == proto_path
        assert tab.protocol.draft.tree()["protocol"]["id"] == PH_PROTOCOL_ID
        channel = tab.panel.channel
        assert channel is not None
        _wait_open(qtbot, channel)
    finally:
        _teardown(qtbot, window)


def test_open_session_dirty_program_cancel_then_discard_runs(
    qtbot: QtBot,
    ui_ctx: UiContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    window = _make_window(qtbot, ui_ctx)
    try:
        tab = window.tab_for(window.sessions.sessions[0])
        assert tab.open_photometer_example() is True
        server = tab._example_server
        assert isinstance(server, PhotometerExampleServer)
        channel = tab.panel.channel
        assert channel is not None
        _wait_open(qtbot, channel)

        tab.programs.add_step_of_kind(StepKind.WAIT)
        assert _is_modified(tab.programs.editor)
        dirty_model = tab.programs.editor.model
        proto_before = tab.protocol.draft.tree()

        status_message_before = tab.example_status_message
        statuses: list[Issue] = []
        tab.panel.status_requested.connect(statuses.append)

        with monkeypatch.context() as m:
            asks = _Asks(m, [1])
            assert tab.open_photometer_example() is False
            assert len(asks.calls) == 1

        assert tab.panel.channel is channel
        assert channel.state is ChannelState.OPEN
        assert tab._example_server is server and not server.closed
        assert tab.programs.editor.model == dirty_model
        assert _is_modified(tab.programs.editor)
        assert tab.protocol.draft.tree() == proto_before
        assert statuses == []
        assert tab.example_status_message == status_message_before
        assert len(ui_ctx.connection_files.list_profiles()[0]) == 1

        with monkeypatch.context() as m:
            asks = _Asks(m, [0])
            assert tab.open_photometer_example() is True
            assert len(asks.calls) == 1

        assert not _is_modified(tab.programs.editor)
        assert tab.programs.editor.model.id == "photometer_simulator_example"
        assert tab.protocol.draft.tree()["protocol"]["id"] == PH_PROTOCOL_ID
        channel_after = tab.panel.channel
        assert channel_after is not None
        _wait_open(qtbot, channel_after)
        window._sync_program_sessions()
        qtbot.waitUntil(lambda: tab.programs.buttons["run"].isEnabled(), timeout=5000)
        QTest.mouseClick(tab.programs.buttons["run"], Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: tab.programs.controller.state is RunState.FINISHED, timeout=10000)
        done = tab.programs.controller.done
        assert done is not None and done.outcome is RunOutcome.COMPLETED
    finally:
        _teardown(qtbot, window)


def test_factory_returning_none_reports_localized_error_and_recovers(
    qtbot: QtBot,
    ui_ctx: UiContext,
    monkeypatch: pytest.MonkeyPatch,
    excepthook_capture: list[BaseException],
) -> None:
    window = _make_window(qtbot, ui_ctx)
    orig_factory = ui_ctx.photometer_server_factory
    assert orig_factory is not None
    try:
        tab = window.tab_for(window.sessions.sessions[0])
        statuses: list[Issue] = []
        tab.panel.status_requested.connect(statuses.append)

        monkeypatch.setattr(ui_ctx, "photometer_server_factory", lambda: None)
        assert tab.open_photometer_example() is False
        QTest.mouseClick(tab.example_button, Qt.MouseButton.LeftButton)
        assert excepthook_capture == []
        assert tab._example_server is None
        assert _server_threads() == []
        assert statuses
        assert statuses[-1].code == "start.example_failed"
        assert statuses[-1].level is Level.ERROR
        assert tab.example_status_message == ui_ctx.t(
            "start.example_failed", reason="photometer server factory returned no server"
        )
        assert ui_ctx.connection_files.list_profiles() == ([], 0)

        monkeypatch.setattr(ui_ctx, "photometer_server_factory", orig_factory)
        QTest.mouseClick(tab.example_button, Qt.MouseButton.LeftButton)
        assert excepthook_capture == []
        channel = tab.panel.channel
        assert channel is not None
        _wait_open(qtbot, channel)
        assert tab._example_server is not None
    finally:
        _teardown(qtbot, window)


def test_connect_disabled_reports_loaded_not_connected_honestly(
    qtbot: QtBot,
    ui_ctx: UiContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    window = _make_window(qtbot, ui_ctx)
    try:
        tab = window.tab_for(window.sessions.sessions[0])
        monkeypatch.setattr(tab.panel.connect_button, "isEnabled", lambda: False)
        assert tab.open_photometer_example() is True
        server = tab._example_server
        assert isinstance(server, PhotometerExampleServer)
        channel = tab.panel.channel
        if channel is not None:
            assert channel.state not in (
                ChannelState.OPEN,
                ChannelState.OPENING,
                ChannelState.RECONNECTING,
            )
        assert tab.example_status_message == ui_ctx.t(
            "start.example_loaded_not_connected", port=str(server.port)
        )
        assert "connecting to" not in tab.example_status_message.lower()

        ui_ctx.translator.set_language("ru")
        tab.retranslate()
        assert tab.open_photometer_example() is True
        expected_ru = ui_ctx.t("start.example_loaded_not_connected", port=str(server.port))
        assert tab.example_status_message == expected_ru
        assert (
            "\u043f\u043e\u0434\u043a\u043b\u044e\u0447\u0430\u0435\u0442\u0441\u044f \u043a"
            not in expected_ru
        )
        assert "\u0451" not in expected_ru and "\u0401" not in expected_ru
        assert "\u2014" not in expected_ru and "\u2013" not in expected_ru
        ui_ctx.translator.set_language("en")
    finally:
        _teardown(qtbot, window)
