"""Protocol commands in a terminal use the checked document of that session."""

from pathlib import Path

import pytest

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot

from protobench.application.protocol_editor import Checked, Draft, Row
from protobench.application.sessions import Session
from protobench.application.settings import monitor
from protobench.domain.transport import ChannelState, PeersChanged, TransactionDone, TxStatus
from protobench.presentation.areas.terminal import TerminalArea
from protobench.presentation.context import UiContext
from protobench.presentation.session_tab import SessionTab
from protobench.presentation.undo_qt import QtHistory
from unit.test_channel_session import make_session


def _tab(qtbot: QtBot, ctx: UiContext) -> SessionTab:
    tab = SessionTab(ctx, Session("s1", "Terminal"), QtHistory(lambda k, a: ctx.t(k, **a)))
    qtbot.addWidget(tab)
    tab.show()
    tab.terminal.mode.setCurrentIndex(tab.terminal.mode.findData("command"))
    return tab


@pytest.mark.parametrize("match", ["echo", "regex"])
def test_named_command_reaches_simulator_and_decodes_reply(
    qtbot: QtBot, ui_ctx: UiContext, match: str
) -> None:
    tab = _tab(qtbot, ui_ctx)
    try:
        assert tab.open_photometer_example()
        channel = tab.panel.channel
        assert channel is not None
        qtbot.waitUntil(lambda: channel.state is ChannelState.OPEN, timeout=5000)
        if match == "regex":
            tab.protocol.change(
                Row("commands", "read_a"),
                "response.match",
                {"mode": "regex", "pattern": "^!", "timeout_ms": 50},
            )
        tab.work.setCurrentIndex(0)
        terminal = tab.terminal
        terminal.line.setText("read_a")
        qtbot.waitUntil(terminal.send.isEnabled, timeout=3000)
        QTest.keyClick(terminal.line, Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: tab.log.stats.rx_bytes >= 6 and channel.manual_allowed)
        replies = [tab.log.enrich(r) for r in tab.log.since(0).records if r.direction == "rx"]
        assert replies[0].command_id == "read_a" and replies[0].decoded
        assert tab.log.stats.tx_bytes == 1
    finally:
        if tab.panel.channel is not None:
            tab.panel.channel.close()
        tab.shutdown()


def test_parameter_validation_repeat_and_editor_change(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path
) -> None:
    tab = _tab(qtbot, ui_ctx)
    channel, worker, _ = make_session()
    terminal = tab.terminal
    terminal.bind(channel, tab.log)
    channel.open()
    channel.drain_control()
    terminal.set_server_mode(True)
    worker.emit(PeersChanged(("a", "b")))
    channel.drain_control()
    terminal.target.setCurrentIndex(1)
    terminal.peer.setCurrentIndex(1)
    try:
        command = Row("commands", "set_t")
        draft = Draft.new("Thermostat", ui_ctx.version).add(command, "Set")
        draft = draft.change(command, "code", "10")
        draft = draft.change(command, "params", [{"id": "target", "type": "u16"}])
        draft = draft.change(
            command, "payload", [{"id": "temp", "kind": "field", "param": "target", "type": "u16"}]
        )
        draft = draft.change(command, "await", "none")
        path = tmp_path / "thermostat.json"
        ui_ctx.protocol_files().save(draft, path, None)
        terminal.line.setText('set_t {"target": 512}')
        assert not terminal.send.isEnabled()
        assert tab.protocol.open_path(path, confirm=False)
        qtbot.waitUntil(terminal.send.isEnabled, timeout=3000)
        assert not terminal.quick_add.isEnabled() and not terminal.buttons.isEnabled()
        assert ui_ctx.settings.get(monitor.MODE) == "command"
        restored = TerminalArea(ui_ctx)
        qtbot.addWidget(restored)
        assert restored.mode.currentData() == "command" and not restored.line.text()
        for text in ["unknown", "set_t", "set_t []", 'set_t {"target": -2}']:
            terminal.line.setText(text)
            assert not terminal.send.isEnabled()
            assert not terminal.repeat_toggle.isEnabled()
        for language in ("ru", "en"):
            ui_ctx.translator.set_language(language)
            terminal.retranslate()
            assert terminal.line.placeholderText() == ui_ctx.t("terminal.placeholder.command")
            assert terminal.quick_add.toolTip() == ui_ctx.t("terminal.command_quick")
        terminal.line.setText('set_t {"target": 512}')
        lease = channel.acquire("program")
        terminal.send.click()
        assert not worker.requests
        lease.release()
        terminal.refresh()
        terminal.period.setValue(60000)
        terminal.count.setValue(4)
        terminal.repeat_toggle.click()
        (request,) = worker.requests
        assert request.data == b"\x10\x02\x00" and request.target == "b"
        assert not bool(channel.manual_allowed)
        worker.emit(TransactionDone(request.tx_id, TxStatus.ANSWERED))
        channel.drain_control()
        assert bool(channel.manual_allowed) and terminal.repeat_toggle.isChecked()
        tab.protocol.change(command, "code", "15")
        terminal._tick()
        assert not terminal.repeat_toggle.isChecked()
        assert len(worker.requests) == 1
        terminal.send.click()
        assert len(worker.requests) == 1
        qtbot.waitUntil(terminal.send.isEnabled)
        terminal.send.click()
        assert worker.requests[-1].data == b"\x15\x02\x00"
        worker.emit(TransactionDone(worker.requests[-1].tx_id, TxStatus.TIMEOUT))
        channel.drain_control()
        assert channel.manual_allowed
    finally:
        channel.close()
        tab.shutdown()


def test_unknown_parameter_does_not_fall_back_to_default_or_advance_counter(
    qtbot: QtBot, ui_ctx: UiContext
) -> None:
    from protobench.domain.model.layout import Code, Field
    from protobench.domain.model.protocol import Command, Parameter, Protocol

    channel, worker, _ = make_session()
    channel.open()
    channel.drain_control()
    terminal = TerminalArea(ui_ctx)
    qtbot.addWidget(terminal)
    terminal.bind(channel, terminal.log)
    protocol = Protocol(
        (Code("code"), Field("reading", "u8", param="level"), Field("seq", "u8", expr="counter()")),
        (Command("set", b"\x01", params=(Parameter("level", "u8", 7),), await_mode="none"),),
    )
    checked = Checked("", (), protocol=protocol)
    terminal.bind_protocol(lambda: checked)
    terminal.mode.setCurrentIndex(terminal.mode.findData("command"))
    terminal.line.setText('set {"levle": 9}')
    assert not terminal.send.isEnabled()
    terminal.send.click()
    assert not worker.requests

    terminal.line.setText("set")
    terminal.period.setValue(60000)
    terminal.count.setValue(2)
    terminal.repeat_toggle.click()
    assert worker.requests[0].data == b"\x01\x07\x00"
    terminal._tick()
    assert len(worker.requests) == 1
    worker.emit(TransactionDone(worker.requests[0].tx_id, TxStatus.SENT))
    channel.drain_control()
    terminal._tick()
    assert worker.requests[1].data == b"\x01\x07\x01"
    assert not terminal.repeat_toggle.isChecked()
    worker.emit(TransactionDone(worker.requests[1].tx_id, TxStatus.TIMEOUT))
    channel.drain_control()
    terminal.line.setText('set {"level": 9}')
    terminal.send.click()
    assert worker.requests[2].data == b"\x01\x09\x02"
    worker.emit(TransactionDone(worker.requests[2].tx_id, TxStatus.SENT))
    channel.drain_control()
    assert channel.manual_allowed and terminal.send.isEnabled()
    terminal.shutdown()
    channel.close()


def test_switch_back_to_literal_modes_keeps_raw_sends(qtbot: QtBot, ui_ctx: UiContext) -> None:
    channel, worker, _ = make_session()
    terminal = TerminalArea(ui_ctx)
    qtbot.addWidget(terminal)
    terminal.bind(channel, terminal.log)
    channel.open()
    channel.drain_control()
    terminal.mode.setCurrentIndex(terminal.mode.findData("command"))
    terminal.line.setText("read_a")
    assert not terminal.send.isEnabled()
    for mode, text, expected in [("text", "read_a", b"read_a\r\n"), ("hex", "21", b"!")]:
        terminal.mode.setCurrentIndex(terminal.mode.findData(mode))
        terminal.ending.setCurrentIndex(terminal.ending.findData("crlf"))
        terminal.line.setText(text)
        assert terminal.quick_add.isEnabled() and terminal.buttons.isEnabled()
        terminal.send.click()
        request = worker.requests[-1]
        assert request.data == expected and request.receive is None
        worker.emit(TransactionDone(request.tx_id, TxStatus.SENT))
        channel.drain_control()
    terminal.shutdown()
    channel.close()
