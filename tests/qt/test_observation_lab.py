"""Observe an artificial mouse or lab router from the disconnected desktop."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtWidgets import QDialog, QFileDialog
from pytestqt.qtbot import QtBot

from observation_samples import (
    ANSWER,
    HOST_ENDPOINT,
    PORT,
    QUERY,
    ROUTER,
    ROUTER_ENDPOINT,
    mouse_capture,
    mouse_example,
    router_example,
)
from protobench.application.connection_profiles import ChannelDraft
from protobench.application.observation import Source
from protobench.application.observation_external import Emit, External, Request
from protobench.application.settings import app_keys
from protobench.application.transport.session import ChannelSession
from protobench.domain.network import UdpSettings
from protobench.domain.transport import ChannelState
from protobench.domain.usb import HidSettings
from protobench.infrastructure.observation import export_trace
from protobench.presentation.context import UiContext
from protobench.presentation.desktop import Desktop
from protobench.presentation.main_window import MainWindow
from protobench.presentation.observation_inputs import InputDialog
from qt.layout_probe import clipped_widgets
from unit.test_observation_usb_provider import _Pipe, _Provider

pytestmark = pytest.mark.qt


@pytest.fixture
def bench(qtbot: QtBot, ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch) -> Iterator[Desktop]:
    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("Passive observation must never open or send on the active channel")

    for name in ("open", "send_manual", "send_manual_command"):
        monkeypatch.setattr(ChannelSession, name, unexpected)
    ui_ctx.discovery = None
    ui_ctx.external = None
    ui_ctx.settings.set(app_keys.CONFIRM_EXIT, False)
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window)
    window.use_desktop()
    window.resize(1040, 680)
    window.show()
    assert window.desktop is not None
    try:
        yield window.desktop
    finally:
        window.shutdown()


def test_disconnected_mouse_reports_sizes_without_exposing_motion(
    bench: Desktop, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = _Provider(monkeypatch)
    mouse = provider.mouse()
    provider.child.stdout = _Pipe(mouse_capture())
    bench.ctx.external = provider.receiver(mouse).ports
    t = bench.ctx.t

    def pick(dialog: InputDialog) -> int:
        assert dialog.mode.currentData() == "usb"
        qtbot.waitUntil(lambda: dialog.first.count() == 1)
        assert not dialog.start.isEnabled() and not provider.calls
        dialog.first.setCurrentIndex(0)
        assert dialog.status.text() == t("observation.mouse")
        return QDialog.DialogCode.Accepted.value

    monkeypatch.setattr(InputDialog, "exec", pick)
    panel = bench.tab.panel
    panel.apply_draft(ChannelDraft(HidSettings()), None)
    bench.nav["connection"].click()
    bench.secondary.click()
    page = bench.owner.observation
    assert page and bench.section == "observation"
    qtbot.waitUntil(lambda: page.model.rowCount() == 5)
    assert page.live and t("observation.mouse") in page.summary.text()
    assert panel.channel and panel.channel.state == ChannelState.CLOSED
    page.table.selectRow(1)
    assert page.model.index(1, 4).data() == "0"
    assert page.model.index(1, 5).data() == t("observation.no_payload")
    assert page.model.index(1, 3).data() == t("observation.direction.tx")
    page.related.click()
    assert page.table.currentIndex().row() == 2
    assert page.model.index(2, 3).data() == t("observation.direction.rx")
    assert page.model.index(2, 4).data() == "3"
    assert page.model.index(2, 5).data() == t("observation.metadata")
    assert page.model.rule_at(page.model.index(2, 4)) == ("length", "3")
    assert page.model.rule_at(page.model.index(2, 5)) is None
    assert "EP 0x81" in page.inspector.route.text()
    assert "0x00000000" in page.inspector.route.text()
    assert not page.hex_view.toPlainText() and not page.inspector.text.toPlainText()
    assert page.hex_view.placeholderText() == t("observation.mouse")
    bench.ctx.translator.set_language("ru")
    assert page.hex_view.placeholderText() == t("observation.mouse")
    assert page.model.index(2, 5).data() == t("observation.metadata")
    page.filters.minimum.setValue(3)
    qtbot.waitUntil(lambda: page.model.rowCount() == 2)
    assert [r.direction for r in page.model.rows] == ["rx", "rx"]
    page.start.click()
    qtbot.waitUntil(lambda: not page.live)
    assert provider.child.closed and panel.channel.state == ChannelState.CLOSED


def test_disconnected_router_frames_run_in_both_directions(
    bench: Desktop, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = Event()

    def stream(request: Request, emit: Emit, stopped: Event) -> None:
        assert request.peer == ROUTER and request.number == PORT and request.mode == "udp"
        for row in router_example().records:
            emit(row)
        if stopped.wait(10):
            done.set()

    def pick(dialog: InputDialog) -> int:
        assert dialog.mode.currentData() == "udp"
        qtbot.waitUntil(lambda: dialog.first.count() == 1)
        dialog.first.setCurrentIndex(0)
        assert not dialog.start.isEnabled()
        dialog.peer.setText(ROUTER)
        dialog.number.setValue(PORT)
        assert dialog.start.isEnabled()
        return QDialog.DialogCode.Accepted.value

    monkeypatch.setattr(InputDialog, "exec", pick)
    bench.ctx.external = External(lambda mode: (Source("lab", "Lab adapter"),), stream)
    panel = bench.tab.panel
    panel.apply_draft(ChannelDraft(UdpSettings()), None)
    bench.nav["connection"].click()
    bench.secondary.click()
    page = bench.owner.observation
    assert page and bench.section == "observation"
    qtbot.waitUntil(lambda: page.model.rowCount() == 2)
    assert page.live and panel.channel and panel.channel.state == ChannelState.CLOSED
    for i, frame in enumerate((QUERY, ANSWER)):
        page.table.selectRow(i)
        assert page.model.index(i, 5).data() == frame.hex(" ").upper()
        assert page.hex_view.toPlainText() == frame.hex(" ").upper()
        assert page.inspector.text.toPlainText().endswith(frame[42:].decode("ascii"))
        route = page.inspector.route.text()
        assert HOST_ENDPOINT in route and ROUTER_ENDPOINT in route
        assert (route.index(HOST_ENDPOINT) < route.index(ROUTER_ENDPOINT)) == (i == 0)
    page.start.click()
    qtbot.waitUntil(lambda: not page.live)
    assert done.is_set() and panel.channel.state == ChannelState.CLOSED


@pytest.mark.parametrize(("language", "theme"), [("en", "light"), ("ru", "dark")])
def test_desktop_opens_examples_and_selects_the_exact_bytes(
    bench: Desktop,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    language: str,
    theme: str,
) -> None:
    bench.ctx.themes.apply(theme)
    bench.ctx.translator.set_language(language)
    bench.nav["observation"].click()
    page = bench.owner.observation
    assert page and not page.live and not page.external.isEnabled()
    path = tmp_path / "example.pbtrace"
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(path), ""))
    export_trace(path, mouse_example())
    bench.secondary.click()
    qtbot.waitUntil(lambda: page.model.rowCount() == 4)
    page.table.selectRow(1)
    assert page.hex_view.toPlainText() == "00 05 FE"
    assert "dY = -2" in page.inspector.fields.itemText(2)
    page.inspector.fields.activated.emit(2)
    assert page.hex_view.textCursor().selectedText() == "FE"
    assert page.inspector.route.isVisible() and "EP 0x81" in page.inspector.route.text()
    qtbot.waitUntil(lambda: not clipped_widgets(page))
    page.related.click()
    assert not page.hex_view.toPlainText()
    assert page.hex_view.placeholderText() == bench.ctx.t("observation.no_payload")
    path = tmp_path / "router.pbtrace"
    export_trace(path, router_example())
    bench.secondary.click()
    qtbot.waitUntil(lambda: page.model.rowCount() == 2)
    page.table.selectRow(1)
    page.inspector.fields.activated.emit(1)
    assert page.hex_view.textCursor().selectedText() == ANSWER[42:].hex(" ").upper()
    assert not page.related.isEnabled()
    qtbot.waitUntil(lambda: not clipped_widgets(page))
