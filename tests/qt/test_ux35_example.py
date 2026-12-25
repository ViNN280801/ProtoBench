"""UX35 built-in photometer simulator example: real button clicks end to end."""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QWidget
from pytestqt.qtbot import QtBot

from protobench.application.connection_profiles import ProfileConflict
from protobench.application.photometer_example import (
    EXAMPLE_PROTOCOL_FILENAME,
    EXAMPLE_ROLE_ID,
    LOOP_COUNT,
    ExampleServerPort,
    example_file_paths,
)
from protobench.application.sessions import Session
from protobench.application.settings.app_keys import CONFIRM_EXIT
from protobench.domain.devices import ChannelKind
from protobench.domain.network import TcpSettings
from protobench.domain.program.runner import RunOutcome, RunState
from protobench.domain.simulator.world_protocol import PH_PROTOCOL_ID
from protobench.domain.transport import ChannelState
from protobench.domain.validation import Issue, Level
from protobench.infrastructure.photometer_example_server import (
    LOCAL_HOST,
    PhotometerExampleServer,
)
from protobench.presentation import messages
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow
from protobench.presentation.session_tab import SessionTab
from protobench.presentation.undo_qt import QtHistory

pytestmark = pytest.mark.qt

RU_BUTTON = (
    "\u041e\u0442\u043a\u0440\u044b\u0442\u044c \u043f\u0440\u0438\u043c\u0435\u0440: "
    "\u0438\u043c\u0438\u0442\u0430\u0442\u043e\u0440 "
    "\u0444\u043e\u0442\u043e\u043c\u0435\u0442\u0440\u0430"
)
RU_NAME = (
    "\u0418\u043c\u0438\u0442\u0430\u0442\u043e\u0440 "
    "\u0444\u043e\u0442\u043e\u043c\u0435\u0442\u0440\u0430"
)


@pytest.fixture
def modal_guard(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    def fake_ask(
        parent: QWidget | None,
        title: str,
        text: str,
        buttons: Any,
        default: int = 0,
        details: str = "",
    ) -> int:
        calls.append(("ask", title))
        return default

    def fake_inform(
        parent: QWidget | None,
        title: str,
        text: str,
        ok: str,
        details: str = "",
        error: bool = False,
    ) -> None:
        calls.append(("inform", title))

    def no_dialog(*args: object, **kwargs: object) -> tuple[str, str]:
        raise AssertionError("unexpected file dialog in photometer example")

    monkeypatch.setattr(messages, "ask", fake_ask)
    monkeypatch.setattr(messages, "inform", fake_inform)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", no_dialog)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", no_dialog)
    return calls


def _make_window(qtbot: QtBot, ctx: UiContext, lang: str = "en") -> MainWindow:
    ctx.settings.set(CONFIRM_EXIT, False)
    ctx.translator.set_language(lang)
    window = MainWindow(ctx)
    qtbot.addWidget(window)
    window.show()
    QApplication.processEvents()
    return window


def _example_server(tab: SessionTab) -> PhotometerExampleServer:
    server = tab._example_server
    assert isinstance(server, PhotometerExampleServer)
    return server


def _close_channel(qtbot: QtBot, tab: SessionTab) -> None:
    channel = tab.panel.channel
    if channel is not None and channel.state not in (
        ChannelState.CLOSED,
        ChannelState.FAILED,
    ):
        channel.close()
        qtbot.waitUntil(
            lambda: channel.state in (ChannelState.CLOSED, ChannelState.FAILED),
            timeout=3000,
        )


def _assert_port_closed(port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(1.0)
        assert probe.connect_ex((LOCAL_HOST, port)) != 0


def test_button_texts_accessibility_and_card_visibility(qtbot: QtBot, ui_ctx: UiContext) -> None:
    history = QtHistory(lambda key, args: ui_ctx.t(key, **args))
    tab = SessionTab(ui_ctx, Session("s-ux35", "Example"), history)
    qtbot.addWidget(tab)
    tab.show()

    button = tab.example_button
    assert button.objectName() == "start_example_photometer"
    assert button.property("role") == "send"
    assert not button.icon().isNull()
    assert button.text() == "Open example: photometer simulator"
    assert button.accessibleName() == ui_ctx.t("start.example_button")
    assert button.toolTip() == ui_ctx.t("start.example_tooltip")
    assert tab.card.isVisible() and button.isVisible()

    ui_ctx.translator.set_language("ru")
    tab.retranslate()
    assert button.text() == RU_BUTTON == ui_ctx.t("start.example_button")
    assert button.accessibleName() == RU_BUTTON
    assert button.toolTip() == ui_ctx.t("start.example_tooltip")
    ui_ctx.translator.set_language("en")
    tab.retranslate()
    assert button.text() == "Open example: photometer simulator"

    tab.panel.set_kind(ChannelKind.TCP_CLIENT)
    assert not tab.card.isVisible()
    tab.panel.set_kind(None)
    assert tab.card.isVisible()
    tab.resize(320, 560)
    QApplication.processEvents()
    assert button.width() <= tab.card.width()

    tab.shutdown()
    tab.shutdown()
    assert tab.open_photometer_example() is False
    assert tab.example_status_message == ui_ctx.t("start.example_unavailable")


def test_real_mouse_click_connects_sends_and_runs_program(
    qtbot: QtBot,
    ui_ctx: UiContext,
    modal_guard: list[tuple[str, str]],
) -> None:
    window = _make_window(qtbot, ui_ctx)
    try:
        session = window.sessions.sessions[0]
        tab = window.tab_for(session)
        assert tab._example_server is None
        assert ui_ctx.connection_files.list_profiles()[0] == []
        qtbot.waitUntil(lambda: tab.example_button.isVisible(), timeout=2000)
        statuses: list[object] = []
        tab.panel.status_requested.connect(statuses.append)

        QTest.mouseClick(tab.example_button, Qt.MouseButton.LeftButton)
        server = _example_server(tab)
        port = server.port
        assert port > 0
        assert not tab.card.isVisible()

        channel = tab.panel.channel
        assert channel is not None
        qtbot.waitUntil(lambda: channel.state is ChannelState.OPEN, timeout=5000)

        entries, errors = ui_ctx.connection_files.list_profiles()
        assert errors == 0 and len(entries) == 1
        saved = entries[0]
        assert saved.profile.name == "Photometer simulator"
        settings = saved.profile.channel.settings
        assert isinstance(settings, TcpSettings)
        assert settings.host == "127.0.0.1" and settings.port == port
        assert tab.panel.saved is not None and tab.panel.saved.path == saved.path
        assert not tab.panel.modified()

        protocol_path, program_path = example_file_paths(ui_ctx.settings_path)
        assert protocol_path.name == EXAMPLE_PROTOCOL_FILENAME
        assert protocol_path.is_file() and program_path.is_file()
        assert tab.protocol.filename == protocol_path
        assert tab.protocol.draft.tree()["protocol"]["id"] == PH_PROTOCOL_ID
        assert len(tab.protocol.draft.items("commands")) == 4
        qtbot.waitUntil(lambda: not tab.protocol.dirty, timeout=3000)

        editor = tab.programs.editor
        assert editor.path == program_path
        assert editor.model.name == "Photometer absorbance example"
        assert not editor.document.modified
        role = editor.model.roles[0]
        assert role.id == EXAMPLE_ROLE_ID
        assert role.protocol.id == PH_PROTOCOL_ID
        assert role.protocol.file == EXAMPLE_PROTOCOL_FILENAME
        assert tab.work.currentWidget() is tab.programs

        assert statuses and isinstance(statuses[-1], Issue)
        last_status = statuses[-1]
        assert isinstance(last_status, Issue)
        assert last_status.code == "start.example_ready"
        assert last_status.level is Level.WARNING
        assert tab.example_status_message == ui_ctx.t("start.example_ready", port=str(port))

        tab.terminal.mode.setCurrentIndex(tab.terminal.mode.findData("hex"))
        tab.terminal.line.setText("21")
        qtbot.waitUntil(lambda: tab.terminal.send.isEnabled(), timeout=2000)
        QTest.mouseClick(tab.terminal.send, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: "read_a" in server.device.command_log, timeout=3000)
        qtbot.waitUntil(lambda: tab.log.stats.rx_bytes >= 6, timeout=3000)
        assert tab.log.stats.tx_bytes >= 1

        window._sync_program_sessions()
        qtbot.waitUntil(lambda: tab.programs.buttons["run"].isEnabled(), timeout=5000)
        QTest.mouseClick(tab.programs.buttons["run"], Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: tab.programs.controller.state is RunState.FINISHED,
            timeout=10000,
        )
        done = tab.programs.controller.done
        assert done is not None
        assert done.outcome is RunOutcome.COMPLETED and done.error is None

        names = server.command_names()
        assert names.count("start") >= 1
        assert names.count("measure") >= LOOP_COUNT
        assert names.count("lamp_off") >= 2
        assert names[-1] == "lamp_off"
        assert server.lamp_on is False
        assert server.world.last_absorbance > 0.3

        runner = tab.programs.controller.service.runner
        assert runner is not None
        records = [e for e in runner.journal if e.kind == "record" and e.step_id == "record_step"]
        assert len(records) == LOOP_COUNT
        assert modal_guard == []
    finally:
        for tab in list(window._tab_of.values()):
            _close_channel(qtbot, tab)
        window.shutdown()
        window.close()
    ctx_lang = ui_ctx.translator.language
    assert ctx_lang == "en"


def test_repeat_click_idempotency_reconnect_and_language_switch(
    qtbot: QtBot,
    ui_ctx: UiContext,
    modal_guard: list[tuple[str, str]],
) -> None:
    window = _make_window(qtbot, ui_ctx, lang="ru")
    try:
        tab = window.tab_for(window.sessions.sessions[0])
        assert tab.example_button.text() == RU_BUTTON
        QTest.mouseClick(tab.example_button, Qt.MouseButton.LeftButton)
        channel = tab.panel.channel
        assert channel is not None
        qtbot.waitUntil(lambda: channel.state is ChannelState.OPEN, timeout=5000)

        server = _example_server(tab)
        port = server.port
        thread = server.thread
        entries, _ = ui_ctx.connection_files.list_profiles()
        assert len(entries) == 1 and entries[0].profile.name == RU_NAME
        profile_path = entries[0].path
        backups = ui_ctx.connection_files.copies(profile_path)
        profile_bytes = profile_path.read_bytes()

        tab.example_button.click()
        assert tab.open_photometer_example() is True
        assert tab._example_server is server
        assert server.thread is thread and server.port == port
        assert channel.state.value == "open"
        again, _ = ui_ctx.connection_files.list_profiles()
        assert len(again) == 1 and again[0].path == profile_path
        assert ui_ctx.connection_files.copies(profile_path) == backups
        assert profile_path.read_bytes() == profile_bytes

        _close_channel(qtbot, tab)
        assert channel.state.value == "closed"
        tab.example_button.click()
        qtbot.waitUntil(lambda: channel.state is ChannelState.OPEN, timeout=5000)
        assert _example_server(tab) is server and server.port == port
        assert len(ui_ctx.connection_files.list_profiles()[0]) == 1

        ui_ctx.translator.set_language("en")
        tab.retranslate()
        assert tab.example_button.text() == "Open example: photometer simulator"
        tab.example_button.click()
        after_en, _ = ui_ctx.connection_files.list_profiles()
        assert len(after_en) == 1
        assert after_en[0].path == profile_path
        assert after_en[0].profile.name == "Photometer simulator"
        tab.example_button.click()
        assert len(ui_ctx.connection_files.list_profiles()[0]) == 1
        assert modal_guard == []
    finally:
        for tab in list(window._tab_of.values()):
            _close_channel(qtbot, tab)
        window.shutdown()
        window.close()
    ui_ctx.translator.set_language("en")


def test_window_close_stops_server_and_new_window_reuses_profile(
    qtbot: QtBot,
    ui_ctx: UiContext,
    modal_guard: list[tuple[str, str]],
) -> None:
    window1 = _make_window(qtbot, ui_ctx)
    tab1 = window1.tab_for(window1.sessions.sessions[0])
    QTest.mouseClick(tab1.example_button, Qt.MouseButton.LeftButton)
    server1 = _example_server(tab1)
    port1 = server1.port
    channel1 = tab1.panel.channel
    assert channel1 is not None
    qtbot.waitUntil(lambda: channel1.state is ChannelState.OPEN, timeout=5000)
    qtbot.waitUntil(lambda: not tab1.protocol.dirty, timeout=3000)
    entries1, _ = ui_ctx.connection_files.list_profiles()
    assert len(entries1) == 1
    first_profile_path = entries1[0].path
    assert not tab1.panel.modified()
    assert not tab1.programs.editor.document.modified

    window1.close()
    assert not window1.isVisible()
    assert bool(server1.closed) and bool(server1.joined)
    assert server1.thread is not None and not server1.thread.is_alive()
    assert tab1._example_server is None
    _assert_port_closed(port1)
    assert modal_guard == []

    window2 = _make_window(qtbot, ui_ctx)
    new_session = window2.new_session()
    assert new_session is not None
    tab2 = window2.tab_for(new_session)
    try:
        qtbot.waitUntil(lambda: tab2.example_button.isVisible(), timeout=2000)
        QTest.mouseClick(tab2.example_button, Qt.MouseButton.LeftButton)
        server2 = _example_server(tab2)
        assert server2 is not server1
        channel2 = tab2.panel.channel
        assert channel2 is not None
        qtbot.waitUntil(lambda: channel2.state is ChannelState.OPEN, timeout=5000)
        entries2, _ = ui_ctx.connection_files.list_profiles()
        assert len(entries2) == 1
        assert entries2[0].path == first_profile_path
        settings = entries2[0].profile.channel.settings
        assert isinstance(settings, TcpSettings)
        assert settings.port == server2.port
        assert modal_guard == []
    finally:
        _close_channel(qtbot, tab2)
        window2.shutdown()
        window2.close()
    assert bool(server2.closed) and bool(server2.joined)
    _assert_port_closed(server2.port)


class _FailingStartServer:
    def __init__(self) -> None:
        self.port = 34567
        self.closed = False

    def start(self) -> None:
        raise RuntimeError("start refused")

    def close(self) -> None:
        self.closed = True


def test_unavailable_factory_and_error_cleanup_branches(
    qtbot: QtBot,
    ui_ctx: UiContext,
    monkeypatch: pytest.MonkeyPatch,
    modal_guard: list[tuple[str, str]],
) -> None:
    history = QtHistory(lambda key, args: ui_ctx.t(key, **args))
    tab = SessionTab(ui_ctx, Session("s-fail", "Fail"), history)
    qtbot.addWidget(tab)
    tab.show()
    orig_factory = ui_ctx.photometer_server_factory
    orig_codec_factory = ui_ctx.experiment_codec_factory
    orig_exp_files = ui_ctx.experiment_files

    try:
        monkeypatch.setattr(ui_ctx, "photometer_server_factory", None)
        tab.example_button.click()
        assert tab.example_status_message == ui_ctx.t("start.example_unavailable")
        assert tab._example_server is None

        monkeypatch.setattr(ui_ctx, "photometer_server_factory", orig_factory)
        monkeypatch.setattr(ui_ctx, "experiment_codec_factory", None)
        assert tab.open_photometer_example() is False
        assert tab.example_status_message == ui_ctx.t("start.example_unavailable")

        monkeypatch.setattr(ui_ctx, "experiment_codec_factory", orig_codec_factory)
        monkeypatch.setattr(ui_ctx, "experiment_files", None)
        assert tab.open_photometer_example() is False
        assert tab.example_status_message == ui_ctx.t("start.example_unavailable")
        monkeypatch.setattr(ui_ctx, "experiment_files", orig_exp_files)

        def raise_os() -> ExampleServerPort:
            raise OSError("bind refused")

        monkeypatch.setattr(ui_ctx, "photometer_server_factory", raise_os)
        assert tab.open_photometer_example() is False
        assert "bind refused" in tab.example_status_message
        assert tab._example_server is None

        fake = _FailingStartServer()
        monkeypatch.setattr(ui_ctx, "photometer_server_factory", lambda: fake)
        assert tab.open_photometer_example() is False
        assert fake.closed is True
        assert tab._example_server is None
        assert "start refused" in tab.example_status_message

        monkeypatch.setattr(ui_ctx, "photometer_server_factory", orig_factory)

        def conflict(path: Path, before: object, after: object) -> None:
            raise ProfileConflict("busy")

        monkeypatch.setattr(ui_ctx.connection_files, "change", conflict)
        assert tab.open_photometer_example() is False
        assert tab._example_server is None
        assert tab.example_status_message == ui_ctx.t("start.example_failed", reason="busy")
    finally:
        tab.shutdown()
        tab.shutdown()
    assert modal_guard == []


def test_panel_without_channel_backend_still_loads_example(
    qtbot: QtBot,
    ui_ctx: UiContext,
    monkeypatch: pytest.MonkeyPatch,
    modal_guard: list[tuple[str, str]],
) -> None:
    monkeypatch.setattr(ui_ctx, "channel_sessions", None)
    history = QtHistory(lambda key, args: ui_ctx.t(key, **args))
    tab = SessionTab(ui_ctx, Session("s-nocb", "No backend"), history)
    qtbot.addWidget(tab)
    tab.show()
    assert tab.panel.channel is None

    QTest.mouseClick(tab.example_button, Qt.MouseButton.LeftButton)
    server = _example_server(tab)
    assert server.port > 0 and not server.closed
    assert tab.protocol.filename is not None
    assert tab.programs.editor.path is not None
    assert tab.example_status_message == ui_ctx.t(
        "start.example_loaded_not_connected", port=str(server.port)
    )

    tab.shutdown()
    assert bool(server.closed) and bool(server.joined)
    _assert_port_closed(server.port)
    assert modal_guard == []


def test_open_path_and_program_refusal_cleanup_branches(
    qtbot: QtBot,
    ui_ctx: UiContext,
    monkeypatch: pytest.MonkeyPatch,
    modal_guard: list[tuple[str, str]],
) -> None:
    history = QtHistory(lambda key, args: ui_ctx.t(key, **args))
    tab = SessionTab(ui_ctx, Session("s-refuse", "Refuse"), history)
    qtbot.addWidget(tab)
    tab.show()
    factory = ui_ctx.photometer_server_factory
    assert factory is not None

    with monkeypatch.context() as m:
        m.setattr(tab.protocol, "open_path", lambda path, *, confirm=True: False)
        assert tab.open_photometer_example() is False
        assert tab._example_server is None
        assert "protocol editor refused" in tab.example_status_message

    with monkeypatch.context() as m:
        m.setattr(tab.programs, "open_from_path", lambda path, *, discard=False: False)
        assert tab.open_photometer_example() is False
        assert tab._example_server is None
        assert "program editor refused" in tab.example_status_message

    # Direct ProtocolArea.open_path guard branches.
    protocol_path, _ = example_file_paths(ui_ctx.settings_path)
    assert protocol_path.is_file()
    assert tab.protocol.open_path(protocol_path) is True
    monkeypatch.setattr(tab.protocol, "recovery", "token")
    assert tab.protocol.open_path(protocol_path) is False
    monkeypatch.setattr(tab.protocol, "recovery", "")
    tab.protocol.shutdown()
    assert tab.protocol.open_path(protocol_path) is False

    # Program default discard=False branch on an unmodified editor.
    _, program_path = example_file_paths(ui_ctx.settings_path)
    assert tab.programs.open_from_path(program_path) is True
    assert tab.programs.open_from_path(program_path, discard=True) is True

    tab.shutdown()
    assert modal_guard == []


def test_existing_server_survives_later_failure_and_disabled_connect(
    qtbot: QtBot,
    ui_ctx: UiContext,
    monkeypatch: pytest.MonkeyPatch,
    modal_guard: list[tuple[str, str]],
) -> None:
    history = QtHistory(lambda key, args: ui_ctx.t(key, **args))
    tab = SessionTab(ui_ctx, Session("s-keep", "Keep"), history)
    qtbot.addWidget(tab)
    tab.show()

    assert tab.open_photometer_example() is True
    server = _example_server(tab)
    qtbot.waitUntil(
        lambda: tab.panel.channel is not None and tab.panel.channel.state.value == "open",
        timeout=5000,
    )

    with monkeypatch.context() as m:

        def empty_error(path: Path, *, confirm: bool = True) -> bool:
            raise RuntimeError()

        m.setattr(tab.protocol, "open_path", empty_error)
        assert tab.open_photometer_example() is False
        assert tab._example_server is server and not bool(server.closed)
        assert "RuntimeError" in tab.example_status_message

    with monkeypatch.context() as m:
        m.setattr(tab.panel.connect_button, "isEnabled", lambda: False)
        assert tab.open_photometer_example() is True

    channel = tab.panel.channel
    assert channel is not None
    _close_channel(qtbot, tab)
    with monkeypatch.context() as m:
        m.setattr(tab.panel.connect_button, "isEnabled", lambda: False)
        assert tab.open_photometer_example() is True
    assert channel.state.value in ("closed", "failed")

    tab.shutdown()
    assert bool(server.closed) and bool(server.joined)
    assert modal_guard == []
