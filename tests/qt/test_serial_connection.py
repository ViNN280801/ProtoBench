"""Serial connection UI: persistence, capabilities, state and real loopback open/close."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItemModel
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.serial_settings import SerialSettingsFacade
from protobench.application.transport.session import ChannelSession
from protobench.domain.devices import ChannelKind
from protobench.domain.transport import (
    ChannelState,
    ControlKind,
    ControlOp,
    SendRequest,
    StateChanged,
)
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.presentation.connection.connection_panel import ConnectionPanel
from protobench.presentation.connection.discovery_qt import DiscoveryBridge
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt
SERIAL = ChannelKind.SERIAL


class PanelWorker:
    def __init__(self) -> None:
        self.delivery: SessionDelivery | None = None
        self.alive = False
        self.controls: list[ControlOp] = []
        self.reconnect_flags: list[bool] = []

    def start(self) -> None:
        assert self.delivery is not None
        self.alive = True
        self.delivery.put(StateChanged(ChannelState.OPEN))

    def submit(self, request: SendRequest) -> None:
        del request

    def cancel(self, tx_id: int) -> None:
        del tx_id

    def control(self, op: ControlOp) -> None:
        self.controls.append(op)

    def reconnect(self) -> None:
        return

    def set_reconnect_enabled(self, enabled: bool) -> None:
        self.reconnect_flags.append(enabled)

    def close(self) -> None:
        assert self.delivery is not None
        self.alive = False
        self.delivery.put(StateChanged(ChannelState.CLOSED))

    def is_alive(self) -> bool:
        return self.alive


@pytest.fixture
def ctx(qtbot: QtBot, tmp_path: Path) -> UiContext:
    del qtbot
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    context = build(app, tmp_path / "serial-ui.ini")
    assert context.discovery is not None
    context.discovery.stop(1.0)
    return context


def make_panel(
    qtbot: QtBot, ctx: UiContext, *, platform: str = "win32"
) -> tuple[ConnectionPanel, PanelWorker, ChannelSession]:
    worker = PanelWorker()
    clock = PerfCounterClock()

    def factory(delivery: SessionDelivery) -> PanelWorker:
        worker.delivery = delivery
        return worker

    session = ChannelSession("panel-test", factory, clock)
    panel = ConnectionPanel(
        ctx,
        DiscoveryBridge(None, None),
        channel_session=session,
        platform=platform,
    )
    qtbot.addWidget(panel)
    panel.show()
    panel.set_kind(SERIAL)
    panel.endpoint.setText("loop://")
    QTest.keyClick(panel.endpoint, Qt.Key.Key_Return)
    return panel, worker, session


def test_open_close_state_and_line_controls(qtbot: QtBot, ctx: UiContext) -> None:
    panel, worker, session = make_panel(qtbot, ctx)
    assert panel.connect_button.isEnabled()
    panel.connect_button.click()
    qtbot.waitUntil(lambda: session.state is ChannelState.OPEN)
    qtbot.waitUntil(lambda: panel.connect_button.text() == ctx.t("connection.disconnect"))
    assert panel.connection_state.text() == ctx.t("channel.state.open")
    assert not panel.type_combo.isEnabled() and not panel.basic.isEnabled()
    assert not panel.endpoint.isEnabled() and not panel.advanced.read_timeout.isEnabled()

    panel.advanced.dtr_button.setChecked(False)
    panel.advanced.rts_button.setChecked(False)
    panel.advanced.break_duration.setValue(300)
    panel.advanced.break_button.click()
    assert worker.controls[:2] == [
        ControlOp(ControlKind.DTR, False),
        ControlOp(ControlKind.RTS, False),
    ]
    assert worker.controls[2].kind is ControlKind.BREAK
    assert worker.controls[2].duration_ms == 300

    panel.connect_button.click()
    qtbot.waitUntil(lambda: session.state is ChannelState.CLOSED)
    assert panel.connect_button.text() == ctx.t("connection.connect")
    assert panel.connection_state.text() == ctx.t("channel.state.closed")
    assert panel.type_combo.isEnabled() and panel.basic.isEnabled()
    assert panel.endpoint.isEnabled() and panel.advanced.read_timeout.isEnabled()


def test_all_serial_widgets_persist_and_restore(qtbot: QtBot, ctx: UiContext) -> None:
    panel, _worker, _session = make_panel(qtbot, ctx)
    panel.baud.setCurrentText("123456")
    panel.data_bits.setCurrentIndex(1)
    panel.parity.setCurrentIndex(3)
    panel.stop_bits.setCurrentIndex(2)
    panel.flow.setCurrentIndex(2)
    panel.more_button.setChecked(True)
    advanced = panel.advanced
    advanced.initial_dtr.setChecked(False)
    advanced.initial_rts.setChecked(False)
    advanced.read_timeout.setValue(17)
    advanced.write_timeout.setValue(234)
    advanced.inter_byte_timeout.setValue(9)
    advanced.rx_buffer.setValue(8192)
    advanced.tx_buffer.setValue(16384)
    advanced.flush_on_open.setChecked(False)
    advanced.rs485_enabled.setChecked(True)
    advanced.exclusive.setChecked(True)
    advanced.min_frame_gap.setValue(5)
    advanced.byte_delay.setValue(2)
    advanced.break_duration.setValue(300)

    stored = SerialSettingsFacade(ctx.settings).load()
    assert stored.baudrate == 123456 and stored.data_bits == 6
    assert stored.parity == "mark" and stored.stop_bits == "2"
    assert stored.flow_control == "dsr_dtr"
    assert stored.initial_dtr is False and stored.initial_rts is False
    assert stored.read_timeout_ms == 17 and stored.write_timeout_ms == 234
    assert stored.inter_byte_timeout_ms == 9
    assert stored.rx_buffer_size == 8192 and stored.tx_buffer_size == 16384
    assert stored.flush_on_open is False and stored.rs485_enabled is True
    assert stored.min_frame_gap_ms == 5 and stored.byte_delay_ms == 2
    assert stored.break_duration_ms == 300 and stored.port == "loop://"

    restored, _worker2, _session2 = make_panel(qtbot, ctx)
    assert restored.baud.currentText() == "123456"
    assert restored.data_bits.currentData() == 6
    assert restored.parity.currentData() == "mark"
    assert restored.stop_bits.currentData() == "2"
    assert restored.flow.currentData() == "dsr_dtr"
    assert restored.advanced.read_timeout.value() == 17
    assert restored.advanced.rx_buffer.value() == 8192
    assert restored.advanced.inter_byte_timeout.value() == 9
    assert restored.advanced.break_duration.value() == 300


def test_unsupported_values_are_disabled_with_visible_translated_reasons(
    qtbot: QtBot, ctx: UiContext
) -> None:
    panel, _worker, _session = make_panel(qtbot, ctx, platform="linux")
    panel.more_button.setChecked(True)
    panel.advanced.expand_all()
    model = panel.stop_bits.model()
    assert isinstance(model, QStandardItemModel)
    assert not model.item(1).isEnabled()
    assert panel.stop_bits_reason.isVisible()
    assert panel.stop_bits_reason.text() == ctx.t("serial.capability.stop_bits_posix")
    assert not panel.advanced.rx_buffer.isEnabled()
    assert panel.advanced.buffer_reason.isVisible()
    assert not panel.advanced.xon_byte.isEnabled()
    assert panel.advanced.xon_reason.text() == ctx.t("serial.capability.custom_xon_xoff")


def test_retranslate_covers_serial_and_connection_state(qtbot: QtBot, ctx: UiContext) -> None:
    panel, _worker, _session = make_panel(qtbot, ctx)
    ctx.translator.set_language("en")
    panel.retranslate()
    ctx.translator.set_language("ru")
    panel.retranslate()
    assert panel.connect_button.text() == ctx.t("connection.connect")
    assert panel.connect_reason.text() == ctx.t("channel.state.closed")
    assert panel.advanced.rs485_group_title() == ctx.t("connection.group.rs485")
    assert ctx.t("connection.disconnect") != ctx.t("connection.connect")


def test_real_loop_url_opens_and_closes_from_the_panel(qtbot: QtBot, ctx: UiContext) -> None:
    assert ctx.channel_sessions is not None
    session = ctx.channel_sessions("real-loop-panel")
    panel = ConnectionPanel(ctx, DiscoveryBridge(None, None), channel_session=session)
    qtbot.addWidget(panel)
    panel.show()
    panel.set_kind(SERIAL)
    panel.endpoint.setText("loop://")
    QTest.keyClick(panel.endpoint, Qt.Key.Key_Return)

    panel.connect_button.click()
    qtbot.waitUntil(lambda: session.state is ChannelState.OPEN, timeout=2000)
    panel.connect_button.click()
    qtbot.waitUntil(lambda: session.state is ChannelState.CLOSED, timeout=2000)


def test_search_and_only_changed_filter_advanced_fields(qtbot: QtBot, ctx: UiContext) -> None:
    panel, _worker, _session = make_panel(qtbot, ctx)
    ctx.translator.set_language("en")
    panel.retranslate()
    panel.more_button.setChecked(True)
    panel.advanced.expand_all()

    panel.advanced.search.setText(ctx.t("connection.serial.read_timeout"))
    assert panel.advanced.read_timeout.isVisible()
    assert not panel.advanced.write_timeout.isVisible()
    panel.advanced.only_changed.setChecked(True)
    assert not panel.advanced.read_timeout.isVisible()
    panel.advanced.read_timeout.setValue(101)
    assert panel.advanced.read_timeout.isVisible()


def test_invalid_custom_baud_blocks_open_and_is_not_persisted(qtbot: QtBot, ctx: UiContext) -> None:
    panel, _worker, session = make_panel(qtbot, ctx)

    panel.baud.setCurrentText("12x")

    assert not panel.connect_button.isEnabled()
    assert panel.connect_reason.text() == ctx.t("serial.error.custom_baud")
    assert SerialSettingsFacade(ctx.settings).load().baudrate == 115200
    assert session.state is ChannelState.CLOSED


def test_advanced_groups_fit_small_and_large_panel_in_both_languages(
    qtbot: QtBot, ctx: UiContext
) -> None:
    from qt.layout_probe import clipped_widgets

    panel, _worker, _session = make_panel(qtbot, ctx)
    panel.more_button.setChecked(True)
    panel.advanced.expand_all()
    for language in ("en", "ru"):
        ctx.translator.set_language(language)
        panel.retranslate()
        for width, height in ((420, 700), (900, 1000)):
            panel.resize(width, height)
            QApplication.processEvents()
            QApplication.processEvents()
            assert clipped_widgets(panel) == []


def test_backend_error_is_translated_again_on_language_switch(qtbot: QtBot, ctx: UiContext) -> None:
    from protobench.domain.transport import ChannelError

    panel, worker, session = make_panel(qtbot, ctx)
    panel.connect_button.click()
    qtbot.waitUntil(lambda: session.state is ChannelState.OPEN)
    ctx.translator.set_language("en")
    panel.retranslate()
    assert worker.delivery is not None
    worker.delivery.put(ChannelError("channel.error.open_failed", (("detail", "port busy"),)))
    worker.delivery.put(StateChanged(ChannelState.FAILED))
    qtbot.waitUntil(lambda: session.state is ChannelState.FAILED)
    qtbot.waitUntil(lambda: "port busy" in panel.connect_reason.text())

    english = panel.connect_reason.text()
    ctx.translator.set_language("ru")
    panel.retranslate()

    assert panel.connect_reason.text() != english
    assert "port busy" in panel.connect_reason.text()
    assert "channel.error" not in panel.connect_reason.text()


def test_manual_line_buttons_follow_applied_settings_at_open_and_reconnect(
    qtbot: QtBot, ctx: UiContext
) -> None:
    panel, worker, session = make_panel(qtbot, ctx)
    panel.advanced.initial_dtr.setChecked(False)
    panel.advanced.initial_rts.setChecked(False)
    panel.connect_button.click()
    qtbot.waitUntil(lambda: session.state is ChannelState.OPEN)

    assert not panel.advanced.dtr_button.isChecked()
    assert not panel.advanced.rts_button.isChecked()
    panel.advanced.dtr_button.setChecked(True)
    panel.advanced.rts_button.setChecked(True)
    assert worker.controls[:2] == [
        ControlOp(ControlKind.DTR, True),
        ControlOp(ControlKind.RTS, True),
    ]

    session.reconnect()
    assert worker.delivery is not None
    worker.delivery.put(StateChanged(ChannelState.OPEN))
    qtbot.waitUntil(lambda: not panel.advanced.dtr_button.isChecked())
    assert not panel.advanced.rts_button.isChecked()
    assert worker.controls[:2] == [
        ControlOp(ControlKind.DTR, True),
        ControlOp(ControlKind.RTS, True),
    ]
