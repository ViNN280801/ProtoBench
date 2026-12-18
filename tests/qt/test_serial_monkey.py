"""Deterministic smart/chaos actions on the Serial panel with a fake worker."""

from __future__ import annotations

import random
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QPushButton
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.serial_settings import SerialSettingsFacade
from protobench.application.transport.session import ChannelSession
from protobench.domain.devices import ChannelKind
from protobench.domain.transport import ChannelState, ControlOp, SendRequest, StateChanged
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.presentation.connection.connection_panel import ConnectionPanel
from protobench.presentation.connection.discovery_qt import DiscoveryBridge
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt


class MonkeyWorker:
    def __init__(self) -> None:
        self.delivery: SessionDelivery | None = None
        self.alive = False

    def start(self) -> None:
        assert self.delivery is not None
        self.alive = True
        self.delivery.put(StateChanged(ChannelState.OPEN))

    def submit(self, request: SendRequest) -> None:
        del request

    def cancel(self, tx_id: int) -> None:
        del tx_id

    def control(self, op: ControlOp) -> None:
        del op

    def reconnect(self) -> None:
        return

    def set_reconnect_enabled(self, enabled: bool) -> None:
        del enabled

    def close(self) -> None:
        assert self.delivery is not None
        self.alive = False
        self.delivery.put(StateChanged(ChannelState.CLOSED))

    def is_alive(self) -> bool:
        return self.alive


def _chaos_action(panel: ConnectionPanel, ctx: UiContext, rng: random.Random, choice: int) -> None:
    if choice == 0:
        buttons = [
            button
            for button in panel.findChildren(QPushButton)
            if button.isVisible() and button.isEnabled()
        ]
        if buttons:
            rng.choice(buttons).click()
    elif choice == 1:
        text = rng.choice(("", "  ", "12x", "0", "115200", "123456", "9" * 100))
        panel.baud.setCurrentText(text)
    elif choice == 2:
        checks = [check for check in panel.advanced.findChildren(QCheckBox) if check.isEnabled()]
        if checks:
            rng.choice(checks).toggle()
    elif choice == 3:
        panel.more_button.toggle()
        if rng.randrange(2):
            panel.advanced.expand_all()
    elif choice == 4:
        panel.advanced.search.setText(rng.choice(("", "timeout", "RS-485", "x" * 300)))
        panel.advanced.only_changed.toggle()
    elif choice == 5:
        ctx.translator.set_language(rng.choice(("en", "ru")))
        panel.retranslate()
    else:
        panel.connect_button.click()
        if rng.randrange(2):
            panel.connect_button.click()


@pytest.mark.parametrize("seed", [17, 42, 81])
def test_serial_panel_chaos_preserves_invariants(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    monkeypatch.chdir(tmp_path)
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = build(app, tmp_path / "monkey.ini")
    assert ctx.discovery is not None
    ctx.discovery.stop(1.0)
    worker = MonkeyWorker()
    clock = PerfCounterClock()

    def factory(delivery: SessionDelivery) -> MonkeyWorker:
        worker.delivery = delivery
        return worker

    session = ChannelSession("monkey", factory, clock)
    panel = ConnectionPanel(ctx, DiscoveryBridge(None, None), channel_session=session)
    qtbot.addWidget(panel)
    panel.show()
    panel.set_kind(ChannelKind.SERIAL)
    panel.endpoint.setText("loop://")
    QTest.keyClick(panel.endpoint, Qt.Key.Key_Return)
    panel.more_button.setChecked(True)
    rng = random.Random(seed)
    actions = 0

    for step in range(100):
        actions += 1
        _chaos_action(panel, ctx, rng, rng.randrange(7))
        QApplication.processEvents()
        assert session.state in set(ChannelState), (seed, step, "state")
        SerialSettingsFacade(ctx.settings).load()
        assert (tmp_path / "monkey.ini").exists(), (seed, step, "settings")
        assert not list(tmp_path.glob("*.tmp")), (seed, step, "temporary files")

    assert actions == 100
    panel.shutdown()
