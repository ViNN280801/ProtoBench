"""Window shortcuts operate the same controls as the current session's buttons."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent
from pytestqt.qtbot import QtBot

from protobench.application.settings.app_keys import CONFIRM_EXIT
from protobench.domain.devices import ChannelKind
from protobench.domain.program.runner import RunState
from protobench.domain.transport import ChannelState, TxStatus
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow
from qt.test_connection_panel import fake_channel_session
from qt.test_w26_program_tab import ROLE_ID, s5_like_tree
from unit.test_w25_support import FakeHandle

pytestmark = pytest.mark.qt


@pytest.fixture
def window(qtbot: QtBot, ui_ctx: UiContext) -> MainWindow:
    ui_ctx.channel_sessions = fake_channel_session
    ui_ctx.settings.set(CONFIRM_EXIT, False)
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    win.show()
    return win


def test_connect_and_disconnect_never_toggle_the_wrong_way(
    window: MainWindow, qtbot: QtBot
) -> None:
    panel = window.tab_for(window.sessions.sessions[0]).panel
    channel = panel.channel
    assert channel is not None

    def state() -> ChannelState:
        return channel.state

    connect = window.actions_["session_connect"]
    disconnect = window.actions_["session_disconnect"]
    assert not connect.isEnabled() and not disconnect.isEnabled()
    panel.set_kind(ChannelKind.TCP_CLIENT)
    panel.net_host.setText("127.0.0.1")
    panel.net_port.setValue(31415)
    assert panel.connect_button.isEnabled() and connect.isEnabled()
    assert not disconnect.isEnabled()
    connect.trigger()
    qtbot.waitUntil(lambda: state() == ChannelState.OPEN)
    assert not connect.isEnabled() and disconnect.isEnabled()
    connect.trigger()
    assert state() == ChannelState.OPEN

    assert window.new_session() is not None
    assert not disconnect.isEnabled()
    disconnect.trigger()
    assert state() == ChannelState.OPEN
    window.go_to_session(1)
    assert disconnect.isEnabled()
    disconnect.trigger()
    qtbot.waitUntil(lambda: state() == ChannelState.CLOSED)
    assert connect.isEnabled() and not disconnect.isEnabled()
    disconnect.trigger()
    assert state() == ChannelState.CLOSED


def test_program_actions_use_active_session_run_controls(
    window: MainWindow, tmp_path: Path, qtbot: QtBot
) -> None:
    tab = window.tab_for(window.sessions.sessions[0])
    area = tab.programs

    def state() -> RunState:
        return area.controller.state

    actions = {
        name: window.actions_[f"program_{name}"] for name in ("run", "pause", "step", "stop")
    }
    assert not any(action.isEnabled() for action in actions.values())
    tree = s5_like_tree()
    tree["roles"][0]["protocol"] = {"id": "meter_proto"}
    path = tmp_path / "test.json"
    path.write_text(json.dumps(tree), "utf-8")
    assert area.open_from_path(path)
    handle = FakeHandle("meter", auto_status=None, finish_on_cancel=True)
    area.set_dry_run_handles({"meter": handle}, {ROLE_ID: "meter"})
    area.dry_run.setChecked(True)
    assert actions["run"].isEnabled()
    area.buttons["run"].setEnabled(False)
    assert not actions["run"].isEnabled()
    actions["run"].trigger()
    assert not area.active
    area.buttons["run"].setEnabled(True)
    actions["run"].trigger()
    assert tab.work.currentWidget() is area
    assert state() == RunState.RUNNING
    assert not actions["run"].isEnabled() and actions["pause"].isEnabled()
    assert not actions["step"].isEnabled() and actions["stop"].isEnabled()

    assert window.new_session() is not None
    assert not any(action.isEnabled() for action in actions.values())
    actions["stop"].trigger()
    assert state() == RunState.RUNNING
    window.go_to_session(1)
    actions["pause"].trigger()
    assert state() == RunState.PAUSED
    assert actions["run"].isEnabled() and actions["step"].isEnabled()
    assert not actions["pause"].isEnabled()
    with qtbot.waitSignal(area.buttons["step"].clicked, timeout=500):
        actions["step"].trigger()
    if state() == RunState.PAUSED:
        actions["run"].trigger()
    assert state() == RunState.RUNNING
    # The simulated device acknowledges the cleanup command once Stop is requested.
    handle.auto_status = TxStatus.ANSWERED
    actions["stop"].trigger()
    qtbot.waitUntil(lambda: not area.active)
    assert actions["run"].isEnabled() and not actions["stop"].isEnabled()
    window.shutdown()
    assert not any(action.isEnabled() for action in actions.values())


def test_deleted_shortcut_filter_does_not_break_shutdown(window: MainWindow) -> None:
    shortcut_filter = window._undo_filter
    shortcut_filter.deleteLater()
    QCoreApplication.sendPostedEvents(shortcut_filter, QEvent.Type.DeferredDelete)
    assert not shiboken6.isValid(shortcut_filter)
    window.shutdown()
    window.shutdown()
