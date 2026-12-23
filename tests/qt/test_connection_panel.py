"""Connection panel, device frames and the Devices window on a fake discovery service."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.devices.aliases import (
    CANONICAL_VIEW,
    DEVICE_HISTORY,
    WAITING_DEVICES,
    AliasBook,
    AliasError,
    AliasRegistry,
)
from protobench.application.devices.endpoints import DeviceHistory
from protobench.application.devices.ports import ResultListener
from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.session import ChannelSession
from protobench.domain.devices import (
    ChannelKind,
    DeviceInfo,
    Prop,
    ScanResult,
    endpoint_key,
    network_keys,
    usb_keys,
)
from protobench.domain.transport import ChannelState, ControlOp, SendRequest, StateChanged
from protobench.domain.validation import issue
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.presentation.connection.connection_panel import SECOND_LINE_ROLE, ConnectionPanel
from protobench.presentation.connection.device_details import DeviceDetailsFrame
from protobench.presentation.connection.device_text import seen_text
from protobench.presentation.connection.devices_window import DevicesWindow
from protobench.presentation.connection.discovery_qt import DiscoveryBridge
from protobench.presentation.context import UiContext
from protobench.presentation.undo_qt import QtHistory

pytestmark = pytest.mark.qt

SERIAL = ChannelKind.SERIAL


def ftdi(path: str = "/dev/ttyUSB0", serial: str = "A1B2C3") -> DeviceInfo:
    props = (
        Prop("identity", "vid", "0403", "pyserial"),
        Prop("identity", "manufacturer", "FTDI", "pyserial"),
        Prop("endpoint:0x81", "direction", "in", "sysfs", True),
        Prop("location", "removable", "odd-token", "sysfs", True),
    )
    keys = usb_keys(0x0403, 0x6001, serial=serial, interface=0, location="1-2:1.0", path=path)
    return DeviceInfo(
        SERIAL, keys, path, path, "FT232R USB UART", props, ("devices.warning.no_access",)
    )


class ConnectionWorker:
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
        self.delivery.finish_io()
        self.delivery.put(StateChanged(ChannelState.CLOSED))

    def is_alive(self) -> bool:
        return self.alive


def fake_channel_session(session_id: str) -> ChannelSession:
    clock = PerfCounterClock()
    worker = ConnectionWorker()

    def factory(delivery: SessionDelivery) -> ConnectionWorker:
        worker.delivery = delivery
        return worker

    return ChannelSession(session_id, factory, clock)


class FakeService:
    """Synchronous DiscoveryService: ``refresh`` delivers the prepared scans."""

    def __init__(self) -> None:
        self.active: frozenset[ChannelKind] = frozenset()
        self.listener: ResultListener | None = None
        self.devices: dict[ChannelKind, tuple[DeviceInfo, ...]] = {SERIAL: (ftdi(),)}
        self.errors: dict[ChannelKind, tuple[str, ...]] = {}

    def set_active(self, kinds: frozenset[ChannelKind]) -> None:
        self.active = kinds

    def refresh(self) -> None:
        for kind in sorted(self.active):
            if self.listener is not None:
                self.listener(
                    ScanResult(kind, self.devices.get(kind, ()), self.errors.get(kind, ()))
                )

    def set_listener(self, listener: ResultListener | None) -> None:
        self.listener = listener

    def stop(self, timeout: float = 2.0) -> bool:
        del timeout
        return True


@pytest.fixture
def ctx(qtbot: QtBot, tmp_path: Path) -> UiContext:
    del qtbot
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    context = build(app, tmp_path / "s.ini")
    assert context.discovery is not None
    context.discovery.stop(1.0)
    return context


@pytest.fixture
def service() -> FakeService:
    return FakeService()


@pytest.fixture
def book(ctx: UiContext) -> AliasBook:
    assert ctx.aliases is not None
    return ctx.aliases


@pytest.fixture
def panel(qtbot: QtBot, ctx: UiContext, service: FakeService, book: AliasBook) -> ConnectionPanel:
    ctx.channel_sessions = fake_channel_session
    bridge = DiscoveryBridge(service, book, clock=lambda: 1000.0)
    widget = ConnectionPanel(ctx, bridge, clock=lambda: 1000.0)
    qtbot.addWidget(widget)
    widget.show()
    return widget


def test_type_first_then_devices(panel: ConnectionPanel, service: FakeService) -> None:
    assert panel.kind is None and panel.device_combo.isVisible()
    assert not panel.device_combo.isEnabled() and panel.device_combo.toolTip()
    assert not panel.refresh_button.isEnabled() and panel.refresh_button.toolTip()
    assert not panel.canonical.isEnabled() and panel.canonical.toolTip()
    assert not panel.basic.isEnabled() and not panel.more_button.isEnabled()
    assert service.active == frozenset()
    panel.set_kind(SERIAL)
    assert service.active == {SERIAL}
    service.refresh()
    assert panel.device_combo.isVisible() and panel.device_combo.count() == 2
    assert panel.device_combo.itemText(0) == "/dev/ttyUSB0"
    entry = panel.current_entry()
    assert entry is not None and entry.key is not None and entry.key.tier == "serial"
    assert "A1B2C3" in panel.about_key.text()
    assert panel.about_warning.isVisible()
    assert panel.connect_button.isEnabled() and panel.connect_button.toolTip()
    count_text = panel.type_combo.itemText(1)
    assert "1" in count_text
    panel.hide()
    assert service.active == frozenset()


def test_type_popup_polls_every_type(panel: ConnectionPanel, service: FakeService) -> None:
    panel.type_combo.popup_visible.emit(True)
    assert len(service.active) == len(ChannelKind)
    panel.type_combo.popup_visible.emit(False)
    assert service.active == frozenset()


def test_rename_canonical_view_and_absent_device(
    panel: ConnectionPanel, service: FakeService, book: AliasBook, ctx: UiContext
) -> None:
    panel.set_kind(SERIAL)
    service.refresh()
    panel.start_rename()
    assert panel.alias_edit.isVisible()
    panel.alias_edit.setText("Photometer")
    panel.finish_rename()
    assert not panel.alias_edit.isVisible()
    assert book.registry.find(SERIAL, ftdi().keys) is not None
    assert panel.device_combo.itemText(0) == "/dev/ttyUSB0"  # canonical view is on
    panel.canonical.setChecked(False)
    assert ctx.settings.get(CANONICAL_VIEW) is False
    assert panel.device_combo.itemText(0) == "Photometer"
    service.devices[SERIAL] = ()
    service.refresh()
    entry = panel.current_entry()
    assert entry is not None and not entry.present
    assert panel.device_combo.itemText(panel.device_combo.currentIndex()).startswith("Photometer")
    assert panel.forget_button.isVisible()
    panel.forget()
    assert len(book.registry) == 0
    assert panel.device_combo.isEnabled()  # the custom-path footer stays available


def test_rename_refusal_and_escape(
    panel: ConnectionPanel, service: FakeService, book: AliasBook, qtbot: QtBot
) -> None:
    service.devices[SERIAL] = (ftdi(), ftdi("/dev/ttyUSB1", "B9"))
    panel.set_kind(SERIAL)
    service.refresh()
    panel.start_rename()
    panel.alias_edit.setText("Same")
    panel.finish_rename()
    panel.select(panel.entries()[1].identity)
    panel.start_rename()
    panel.alias_edit.setText("same")
    panel.finish_rename()
    assert panel.alias_error.isVisible() and panel.alias_edit.isVisible()
    QTest.keyClick(panel.alias_edit, Qt.Key.Key_Escape)
    assert not panel.alias_edit.isVisible()
    assert len(book.registry) == 1


def test_scan_errors_are_shown_per_type(
    panel: ConnectionPanel, service: FakeService, ctx: UiContext
) -> None:
    service.errors[ChannelKind.USB] = ("devices.error.scan_failed",)
    panel.set_kind(ChannelKind.USB)
    assert panel.scan_state.text() == ctx.t("connection.scanning")
    service.refresh()
    assert panel.scan_state.text() == ctx.t("devices.error.scan_failed")
    assert panel.device_combo.itemText(0) == ctx.t("connection.no_devices")


def test_network_types_show_their_fields(panel: ConnectionPanel) -> None:
    panel.set_kind(ChannelKind.TCP_CLIENT)
    assert panel.endpoint.isVisible() and panel.basic.currentIndex() == 2
    panel.set_kind(ChannelKind.SERIAL)
    assert panel.endpoint.isVisible() and panel.basic.currentIndex() == 1
    panel.set_kind(ChannelKind.HID)
    assert panel.basic.currentIndex() == 0
    panel.more_button.setChecked(True)
    assert panel.more_hint.isVisible()


def test_details_frame_lists_and_copies(
    qtbot: QtBot, panel: ConnectionPanel, service: FakeService, ctx: UiContext
) -> None:
    panel.set_kind(SERIAL)
    service.refresh()
    closed: list[bool] = []
    frame = DeviceDetailsFrame(ctx, lambda: closed.append(True))
    qtbot.addWidget(frame)
    frame.show_entry(None)
    assert not frame.copy_button.isEnabled()
    frame.show_entry(panel.current_entry())
    lines = frame.lines()
    assert any(line.endswith(": 0403") for line in lines)
    assert any(ctx.t("device.value.in") in line for line in lines)
    assert any(line.endswith(": odd-token") for line in lines)  # unknown token shown raw
    assert not any(line.startswith("[") for line in lines)
    frame.copy()
    assert QApplication.clipboard().text().splitlines() == lines
    frame.close_button.click()
    assert closed == [True]
    QTest.keyClick(frame, Qt.Key.Key_Escape)
    assert closed == [True, True]


def test_devices_window(qtbot: QtBot, ctx: UiContext, book: AliasBook) -> None:
    window = DevicesWindow(ctx, book, clock=lambda: 5.0)
    qtbot.addWidget(window)
    assert not window.empty.isHidden() and window.table.rowCount() == 0
    from protobench.application.devices.aliases import Fingerprint

    book.rename(SERIAL, ftdi().keys[0], "Bench", Fingerprint("/dev/ttyUSB0"), 1)
    assert window.table.rowCount() == 1 and window.table.item(0, 1).text() == "Bench"  # type: ignore[union-attr]
    window.table.item(0, 1).setText("Renamed")  # type: ignore[union-attr]
    assert book.registry.records()[0].alias == "Renamed"
    window.table.item(0, 1).setText("x" * 500)  # type: ignore[union-attr]
    assert not window.error.isHidden()
    window.table.setCurrentCell(0, 0)
    window.forget_selected()
    assert len(book.registry) == 0 and window.table.rowCount() == 0
    window.accept()
    book.rename(SERIAL, ftdi().keys[0], "After", Fingerprint(), 2)  # no listener left


def test_bridge_without_service(ctx: UiContext) -> None:
    bridge = DiscoveryBridge(None, None)
    bridge.want(1, SERIAL)
    bridge.want_all(True)
    bridge.refresh()
    bridge.stop()
    assert not bridge.available and bridge.last(SERIAL) is None and bridge.aliases is None
    bridge._deliver("not a scan")  # ignored
    registry = AliasRegistry()
    assert len(registry) == 0


def test_panel_rename_and_forget_are_undoable(
    qtbot: QtBot, ctx: UiContext, service: FakeService, book: AliasBook
) -> None:
    history = QtHistory(lambda key, args: key)
    bridge = DiscoveryBridge(service, book, clock=lambda: 1000.0)
    panel = ConnectionPanel(ctx, bridge, clock=lambda: 1000.0, push=history.push)
    qtbot.addWidget(panel)
    panel.show()
    panel.set_kind(SERIAL)
    service.refresh()
    for text in ("First", "Second"):
        panel.start_rename()
        panel.alias_edit.setText(text)
        panel.finish_rename()
    assert book.registry.find(SERIAL, ftdi().keys).alias == "Second"  # type: ignore[union-attr]
    assert history.stack.undoText() == "undo.label.rename_device"
    history.stack.undo()
    assert book.registry.find(SERIAL, ftdi().keys).alias == "First"  # type: ignore[union-attr]
    history.stack.redo()
    assert book.registry.find(SERIAL, ftdi().keys).alias == "Second"  # type: ignore[union-attr]
    history.stack.undo()
    history.stack.undo()
    assert len(book.registry) == 0
    service.devices[SERIAL] = ()
    history.stack.redo()
    service.refresh()
    panel.forget()
    assert len(book.registry) == 0
    assert history.stack.undoText() == "undo.label.forget_device"
    history.stack.undo()
    assert len(book.registry) == 1  # the panel refreshes itself from the book


def test_devices_window_pushes_undoable_edits(
    qtbot: QtBot, ctx: UiContext, book: AliasBook
) -> None:
    from protobench.application.devices.aliases import Fingerprint

    history = QtHistory(lambda key, args: key)
    window = DevicesWindow(ctx, book, clock=lambda: 5.0, push=history.push)
    qtbot.addWidget(window)
    book.rename(SERIAL, ftdi().keys[0], "Bench", Fingerprint("/dev/ttyUSB0"), 1)
    window.table.item(0, 1).setText("Renamed")  # type: ignore[union-attr]
    assert book.registry.records()[0].alias == "Renamed"
    history.stack.undo()
    assert book.registry.records()[0].alias == "Bench"
    assert window.table.item(0, 1).text() == "Bench"  # type: ignore[union-attr]
    window.table.setCurrentCell(0, 0)
    window.forget_selected()
    assert len(book.registry) == 0 and window.table.rowCount() == 0
    history.stack.undo()
    assert len(book.registry) == 1 and window.table.rowCount() == 1


def test_rename_stays_with_its_original_device_after_removal(
    panel: ConnectionPanel, service: FakeService, book: AliasBook
) -> None:
    first = ftdi()
    second = ftdi("/dev/ttyUSB1", "B9")
    service.devices[SERIAL] = (first, second)
    panel.set_kind(SERIAL)
    service.refresh()
    panel.select(panel.entries()[1].identity)
    panel.start_rename()
    panel.alias_edit.setText("Photometer")

    service.devices[SERIAL] = (first,)
    service.refresh()
    panel.finish_rename()

    assert book.registry.get(SERIAL, second.keys[0]).alias == "Photometer"  # type: ignore[union-attr]
    assert book.registry.get(SERIAL, first.keys[0]) is None
    assert panel.current_entry() is not None
    assert panel.current_entry().key == second.keys[0]  # type: ignore[union-attr]
    assert not panel.current_entry().present  # type: ignore[union-attr]


def test_identical_scans_do_not_reset_popup_and_changes_wait_until_it_closes(
    qtbot: QtBot, panel: ConnectionPanel, service: FakeService
) -> None:
    service.devices[SERIAL] = (ftdi(), ftdi("/dev/ttyUSB1", "B9"))
    panel.set_kind(SERIAL)
    service.refresh()
    panel.select(panel.entries()[1].identity)
    panel.device_combo.showPopup()
    view = panel.device_combo.view()
    assert view.isVisible()
    view.setCurrentIndex(panel.device_combo.model().index(1, 0))
    resets: list[int] = []
    removals: list[int] = []
    panel.device_combo.model().modelReset.connect(lambda: resets.append(1))
    panel.device_combo.model().rowsRemoved.connect(lambda *_args: removals.append(1))

    for _ in range(3):
        service.refresh()

    assert resets == [] and removals == []
    assert view.currentIndex().row() == 1
    assert panel.current_entry().alias == ""  # type: ignore[union-attr]
    service.devices[SERIAL] = (*service.devices[SERIAL], ftdi("/dev/ttyUSB2", "C8"))
    service.refresh()
    assert panel.device_combo.count() == 3
    panel.device_combo.hidePopup()
    qtbot.waitUntil(lambda: panel.device_combo.count() == 4)
    assert resets or removals


def test_unaliased_selection_is_reserved_until_the_same_device_returns(
    panel: ConnectionPanel, service: FakeService
) -> None:
    first = ftdi()
    second = ftdi("/dev/ttyUSB1", "B9")
    service.devices[SERIAL] = (first, second)
    panel.set_kind(SERIAL)
    service.refresh()
    selected = panel.entries()[1].identity
    panel.select(selected)

    service.devices[SERIAL] = (first,)
    service.refresh()
    assert panel._selected == selected
    assert panel.current_entry() is None
    assert panel.device_combo.currentIndex() == -1

    service.devices[SERIAL] = (first, second)
    service.refresh()
    assert panel.current_entry().identity == selected  # type: ignore[union-attr]


def test_two_line_items_short_key_and_found_count(
    panel: ConnectionPanel, service: FakeService, book: AliasBook, ctx: UiContext
) -> None:
    panel.set_kind(SERIAL)
    service.refresh()
    panel.start_rename()
    panel.alias_edit.setText("Photometer")
    panel.finish_rename()

    second = panel.device_combo.itemData(0, SECOND_LINE_ROLE)
    assert "Photometer" in second and "0403:6001" in second and "A1B2C3" in second
    assert "1" in panel.found_count.text()
    assert "/dev/ttyUSB0" in panel.about_fields.text()
    assert "FTDI" in panel.about_fields.text()
    assert ctx.t("connection.no_alias") not in second


def test_absent_group_wait_and_forget(
    qtbot: QtBot, panel: ConnectionPanel, service: FakeService, book: AliasBook, ctx: UiContext
) -> None:
    calls: list[int] = []
    panel._not_implemented = lambda: calls.append(1)
    panel.set_kind(SERIAL)
    service.refresh()
    panel.start_rename()
    panel.alias_edit.setText("Photometer")
    panel.finish_rename()
    service.devices[SERIAL] = ()
    service.refresh()

    headings = [
        row
        for row in range(panel.device_combo.count())
        if panel.device_combo.itemText(row) == ctx.t("connection.absent_group")
    ]
    assert len(headings) == 1
    flags = panel.device_combo.model().flags(panel.device_combo.model().index(headings[0], 0))
    assert not flags & Qt.ItemFlag.ItemIsEnabled
    assert panel.wait_button.isVisible() and panel.forget_button.isVisible()
    panel.wait_button.click()
    assert len(ctx.settings.get(WAITING_DEVICES)) == 1

    service.devices[SERIAL] = (ftdi(),)
    service.refresh()
    channel = panel.channel
    assert channel is not None
    qtbot.waitUntil(lambda: channel.state is ChannelState.OPEN)
    assert calls == []
    assert ctx.settings.get(WAITING_DEVICES) == ()
    service.devices[SERIAL] = ()
    service.refresh()
    panel.forget()
    assert len(book.registry) == 0


def test_full_details_have_first_seen_profiles_and_localized_dates(
    qtbot: QtBot, panel: ConnectionPanel, service: FakeService, ctx: UiContext
) -> None:
    panel.set_kind(SERIAL)
    service.refresh()
    panel.start_rename()
    panel.alias_edit.setText("Photometer")
    panel.finish_rename()
    service.refresh()
    ctx.translator.set_language("ru")
    frame = DeviceDetailsFrame(ctx, lambda: None)
    qtbot.addWidget(frame)
    frame.show_entry(panel.current_entry())
    lines = frame.lines()

    assert any(ctx.t("device.prop.first_seen") in line for line in lines)
    assert any(ctx.t("device.prop.profiles") in line for line in lines)
    assert seen_text(ctx, 1000) in lines[3] or any(seen_text(ctx, 1000) in line for line in lines)


def test_manual_endpoint_and_serial_path_use_persistent_history(
    qtbot: QtBot, ctx: UiContext, service: FakeService, book: AliasBook
) -> None:
    bridge = DiscoveryBridge(service, book, clock=lambda: 1000.0)
    panel = ConnectionPanel(ctx, bridge, clock=lambda: 1000.0)
    qtbot.addWidget(panel)
    panel.show()
    panel.set_kind(ChannelKind.TCP_CLIENT)
    panel.endpoint.setText("Example.ORG:502")
    QTest.keyClick(panel.endpoint, Qt.Key.Key_Return)
    panel.endpoint.setText("[::1]:80")
    QTest.keyClick(panel.endpoint, Qt.Key.Key_Return)

    assert panel.current_entry().key == endpoint_key("::1", 80)  # type: ignore[union-attr]
    assert DeviceHistory(ctx.settings).keys(ChannelKind.TCP_CLIENT) == (
        endpoint_key("::1", 80),
        endpoint_key("example.org", 502),
    )
    assert len(ctx.settings.get(DEVICE_HISTORY)) == 2
    names = [panel.device_combo.itemText(row) for row in range(panel.device_combo.count())]
    assert any(name.startswith("example.org:502") for name in names)
    assert any(name.startswith("[::1]:80") for name in names)

    panel.set_kind(SERIAL)
    panel.endpoint.setText("socket://192.0.2.9:4001")
    QTest.keyClick(panel.endpoint, Qt.Key.Key_Return)
    assert panel.current_entry().info.open_target == "socket://192.0.2.9:4001"  # type: ignore[union-attr]


def test_network_interface_identity_and_wildcard_free_counts(
    panel: ConnectionPanel, service: FakeService
) -> None:
    def address(system: str, fam: str) -> DeviceInfo:
        return DeviceInfo(
            ChannelKind.TCP_SERVER,
            (endpoint_key(system, None),),
            system,
            system,
            description="eth0",
            properties=(
                Prop("identity", "if_name", "eth0", "psutil"),
                Prop("addresses", fam, system, "psutil"),
            ),
        )

    wildcard = DeviceInfo(
        ChannelKind.TCP_SERVER,
        (endpoint_key("0.0.0.0", None),),
        "0.0.0.0",
        "0.0.0.0",
        properties=(Prop("identity", "if_name", "any", "psutil", True),),
    )
    service.devices[ChannelKind.TCP_SERVER] = (wildcard, address("192.0.2.15", "ipv4"))
    service.devices[ChannelKind.ETHERNET] = (
        DeviceInfo(
            ChannelKind.ETHERNET,
            network_keys("10:ff:e0:f4:63:be", "eth0"),
            "eth0",
            "eth0",
            properties=(Prop("identity", "mac", "10:ff:e0:f4:63:be", "psutil"),),
        ),
    )
    panel.set_kind(ChannelKind.TCP_SERVER)
    service.refresh()

    assert ChannelKind.ETHERNET in service.active
    panel.select(panel.entries()[1].identity)
    assert panel.current_entry().system_name == "eth0"  # type: ignore[union-attr]
    assert panel.current_entry().key.tier == "mac"  # type: ignore[union-attr]
    assert panel.type_combo.itemText(3).endswith("1")
    assert "1" in panel.found_count.text() and "2" not in panel.found_count.text()


def test_alias_save_failure_is_translated_and_reported(
    panel: ConnectionPanel,
    service: FakeService,
    ctx: UiContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    panel.set_kind(SERIAL)
    service.refresh()
    monkeypatch.setattr(ctx.settings, "sync", lambda: issue("settings.save_failed"))
    statuses: list[str] = []
    panel.status_requested.connect(lambda found: statuses.append(found.code))
    panel.start_rename()
    panel.alias_edit.setText("Photometer")
    panel.finish_rename()

    assert panel.alias_error.isVisible()
    assert panel.alias_error.text() == ctx.t("settings.save_failed")
    assert statuses == ["settings.save_failed"]


def test_devices_window_reports_alias_save_failure(
    qtbot: QtBot, ctx: UiContext, book: AliasBook, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.application.devices.aliases import Fingerprint

    window = DevicesWindow(ctx, book, clock=lambda: 5.0)
    qtbot.addWidget(window)
    book.rename(SERIAL, ftdi().keys[0], "Bench", Fingerprint(), 1)
    monkeypatch.setattr(ctx.settings, "sync", lambda: issue("settings.save_failed"))

    window.table.item(0, 1).setText("Renamed")  # type: ignore[union-attr]

    assert not window.error.isHidden() and window.error.text() == ctx.t("settings.save_failed")


def test_f2_in_popup_and_closed_combo_renames_the_device(
    panel: ConnectionPanel, service: FakeService
) -> None:
    service.devices[SERIAL] = (ftdi(), ftdi("/dev/ttyUSB1", "B9"))
    panel.set_kind(SERIAL)
    service.refresh()
    panel.device_combo.showPopup()
    view = panel.device_combo.view()
    view.setCurrentIndex(panel.device_combo.model().index(1, 0))
    expected = panel.entries()[1].identity

    override = QKeyEvent(
        QEvent.Type.ShortcutOverride, Qt.Key.Key_F2, Qt.KeyboardModifier.NoModifier
    )
    assert QApplication.sendEvent(view, override)
    assert not panel.alias_edit.isVisible()
    pressed = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F2, Qt.KeyboardModifier.NoModifier)
    assert QApplication.sendEvent(view, pressed)
    assert panel.alias_edit.isVisible() and panel._selected == expected
    assert not view.isVisible()
    panel.cancel_rename()

    closed = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F2, Qt.KeyboardModifier.NoModifier)
    assert QApplication.sendEvent(panel.device_combo, closed)
    assert panel.alias_edit.isVisible()


def test_forget_conflicts_are_visible_in_both_editors(
    qtbot: QtBot,
    panel: ConnectionPanel,
    service: FakeService,
    ctx: UiContext,
    book: AliasBook,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    panel.set_kind(SERIAL)
    service.refresh()
    panel.start_rename()
    panel.alias_edit.setText("Photometer")
    panel.finish_rename()
    service.devices[SERIAL] = ()
    service.refresh()

    def conflict(*_args: object) -> None:
        raise AliasError("devices.error.alias_conflict")

    monkeypatch.setattr(book, "forget", conflict)
    panel.forget()
    assert panel.alias_error.isVisible()
    assert panel.alias_error.text() == ctx.t("devices.error.alias_conflict")

    window = DevicesWindow(ctx, book)
    qtbot.addWidget(window)
    window.table.setCurrentCell(0, 0)
    window.forget_selected()
    assert not window.error.isHidden()
    assert window.error.text() == ctx.t("devices.error.alias_conflict")


@pytest.mark.parametrize("kind", [ChannelKind.USB, ChannelKind.HID])
def test_usb_panel_round_trip(
    panel: ConnectionPanel, service: FakeService, ctx: UiContext, qtbot: QtBot, kind: ChannelKind
) -> None:
    from dataclasses import replace

    from protobench.application.transport.usb_settings import UsbSettingsFacade
    from protobench.domain.usb import HidSettings, UsbSettings

    panel.set_kind(kind)
    assert not panel.connect_button.isEnabled()
    info = replace(ftdi(), kind=kind, warnings=())
    service.devices[kind] = (info,)
    service.refresh()
    assert panel.current_entry() is None
    panel.select(panel.entries()[0].identity)
    assert panel.connect_button.isEnabled()
    facade = UsbSettingsFacade(ctx.settings)
    editor = panel.usb if kind == ChannelKind.USB else panel.hid
    assert editor.isVisible()
    editor.mode.setCurrentIndex(2)
    if kind == ChannelKind.USB:
        editor.spins["configuration"].setValue(4)
        value: UsbSettings | HidSettings = UsbSettings(transfer="control", configuration=4)
        assert facade.load_usb() == value
        assert not editor.spins["endpoint_in"].isEnabled()
        assert editor.spins["request_type"].isEnabled()
    else:
        editor.spins["report_length"].setValue(12)
        value = HidSettings(report="feature", report_length=12)
        assert facade.load_hid() == value
    draft = panel.draft()
    assert draft and draft.settings == value
    editor.mode.setCurrentIndex(0)
    panel.apply_draft(draft, None)
    assert panel.draft() == draft
    panel.connect_button.click()
    channel = panel.channel
    assert channel
    qtbot.waitUntil(lambda: channel.state == ChannelState.OPEN)
    assert not editor.isEnabled()
    assert ctx.channel_kinds and ctx.channel_kinds.device(channel.session_id) == (draft, info)
    assert panel.usb_request.isVisible() and panel.usb_request.isEnabled()
    panel.usb_request.click()
    assert not channel.manual_allowed
    panel.connect_button.click()
    qtbot.waitUntil(lambda: channel.state == ChannelState.CLOSED)


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32", "other"])
def test_usb_enable_rules(
    qtbot: QtBot, ctx: UiContext, service: FakeService, book: AliasBook, platform: str
) -> None:
    from dataclasses import replace
    from protobench.application.connection_profiles import ChannelDraft
    from protobench.domain.usb import UsbSettings

    ctx.channel_sessions = fake_channel_session
    panel = ConnectionPanel(ctx, DiscoveryBridge(service, book), platform=platform)
    qtbot.addWidget(panel)
    panel.show()
    panel.set_kind(ChannelKind.USB)
    device = replace(ftdi(), kind=ChannelKind.USB, warnings=())
    service.devices[device.kind] = (device,)
    service.refresh()
    panel.apply_draft(ChannelDraft(UsbSettings()), None)
    assert panel.current_entry() is None
    draft = ChannelDraft(UsbSettings(detach=True), device=device.keys[0])
    panel.apply_draft(draft, None)
    assert panel.usb.detach.isEnabled() == (platform == "linux")
    assert panel.usb.detach.isChecked() == (platform == "linux")
    for field, label in panel.usb.labels.items():
        assert label.buddy().toolTip(), field
    assert panel.connect_button.isEnabled() == (platform != "other")
    if platform == "other":
        assert ctx.t("usb.error.platform") in panel.connect_reason.text()
        return
    for warning, key in (("devices.warning.no_access", "access"), ("usb.error.winusb", "winusb")):
        service.devices[device.kind] = (replace(device, warnings=(warning,)),)
        service.refresh()
        assert not panel.connect_button.isEnabled()
        assert ctx.t(f"usb.error.{key}") in panel.connect_reason.text()
    service.devices[device.kind] = (replace(device, keys=()),)
    service.refresh()
    assert not panel.connect_button.isEnabled()
    panel.select(panel.entries()[0].identity)
    panel.retry.enabled.setChecked(True)
    assert not panel.connect_button.isEnabled()
    assert ctx.t("usb.error.unstable") in panel.connect_reason.text()
    panel.retry.enabled.setChecked(False)
    assert panel.connect_button.isEnabled()


@pytest.mark.parametrize("kind", [ChannelKind.USB, ChannelKind.HID])
def test_usb_capture_unavailable(
    qtbot: QtBot, ctx: UiContext, kind: ChannelKind, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import MagicMock
    from protobench.presentation.areas.capture import CaptureControls
    from protobench.application.exchange import Exchange
    from protobench.presentation import messages

    controls = CaptureControls(ctx)
    qtbot.addWidget(controls)
    controls.log = Exchange("fake")
    controls.log.configure(kind, False)
    controls.format.setCurrentIndex(controls.format.findData("pcapng"))
    assert ctx.t("monitor.unsupported") in controls.status.text()
    inform = MagicMock()
    monkeypatch.setattr(messages, "inform", inform)
    controls.start()
    inform.assert_called_once()
    assert not controls.writers


@pytest.mark.parametrize("kind", [ChannelKind.USB, ChannelKind.HID])
def test_usb_long_text_wraps(
    panel: ConnectionPanel, service: FakeService, qtbot: QtBot, kind: ChannelKind, ctx: UiContext
) -> None:
    from dataclasses import replace
    from PySide6.QtWidgets import QScrollArea
    from .layout_probe import clipped_widgets

    panel.set_kind(kind)
    info = replace(
        ftdi(),
        kind=kind,
        system_name="X" * 130,
        open_target="Y" * 250,
        description="Z" * 160,
        warnings=(),
    )
    service.devices[kind] = (info,)
    service.refresh()
    assert panel.about_name.text() == ctx.t("usb.choose")
    panel.select(panel.entries()[0].identity)
    assert "..." in panel.about_name.text()
    assert info.system_name in panel.about_name.toolTip()
    editor = panel.usb if kind == ChannelKind.USB else panel.hid
    for language, theme, width in (("ru", "dark", 320), ("en", "light", 720)):
        ctx.translator.set_language(language)
        ctx.themes.apply(theme)
        panel.retranslate()
        panel.resize(width, 600)
        scroll = panel.findChild(QScrollArea)
        assert scroll
        for i in range(3):
            editor.mode.setCurrentIndex(i)
            for _ in range(3):
                QApplication.processEvents()
            assert scroll.horizontalScrollBar().maximum() == 0
            assert clipped_widgets(editor) == []
            assert editor.mode.currentText() == ctx.t(f"usb.mode.{editor.mode.currentData()}")


@pytest.mark.parametrize(
    "kind,reconnect,location",
    [
        (ChannelKind.USB, False, False),
        (ChannelKind.USB, True, False),
        (ChannelKind.HID, False, False),
        (ChannelKind.HID, True, False),
        (ChannelKind.USB, True, True),
    ],
)
def test_usb_worker_only_sends_on_request(
    reconnect: bool,
    location: bool,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: ChannelKind,
) -> None:
    from dataclasses import replace
    from threading import get_ident
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from unit.test_usb_transports import generic, SETTINGS, INFO, HID, cached_usb_scan
    from protobench import app, lazy
    from protobench.application.transport.session import EventKind
    from protobench.domain.transport import Rx
    from protobench.domain.usb import HidSettings

    gui = get_ident()
    calls: list[int] = []
    info = INFO if kind == ChannelKind.USB else HID
    service = FakeService()
    initial = cached_usb_scan(4, 5).devices if location else (info,)
    service.devices[kind] = initial

    def scan() -> ScanResult:
        calls.append(get_ident())
        return ScanResult(kind, service.devices[kind])

    def reply(*args: object, **kwargs: object) -> bytes:
        calls.append(get_ident())
        return b"data" if kind == ChannelKind.USB else b"\x03data"

    usb_cfg = replace(SETTINGS, transfer="control", detach=False)
    _, dev, usb = generic(usb_cfg)
    if location:
        dev.serial_number = "ABC"
    hid = MagicMock()
    hid_device = hid.device.return_value
    hid_device.get_serial_number_string.return_value = "f"
    transfer = dev.ctrl_transfer if kind == ChannelKind.USB else hid_device.get_feature_report
    transfer.side_effect = reply
    monkeypatch.setattr(app, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(
        app, "build_discoveries", lambda *a, **kw: {kind: SimpleNamespace(scan=scan)}
    )
    monkeypatch.setattr(lazy, "usb", lambda: usb)
    monkeypatch.setattr(lazy, "libusb_package", MagicMock())
    monkeypatch.setattr(lazy, "hid", lambda: hid)
    application = QApplication.instance()
    assert isinstance(application, QApplication)
    ctx = build(application, tmp_path / "usb.ini")
    assert ctx.discovery and ctx.aliases
    ctx.discovery.stop()
    panel = ConnectionPanel(ctx, DiscoveryBridge(service, ctx.aliases), platform="win32")
    qtbot.addWidget(panel)
    panel.show()
    panel.set_kind(kind)
    service.refresh()
    panel.select(panel.entries()[0].identity)
    if kind == ChannelKind.USB:
        panel.usb.restore(usb_cfg)
    else:
        panel.hid.restore(HidSettings("feature", 3, 4))
    channel = panel.channel
    assert channel
    received: list[object] = []
    from protobench.domain.transport import ChannelError

    errors: list[object] = []
    channel.subscribe(frozenset({EventKind.ERROR}), errors.append)
    panel.retry.enabled.setChecked(reconnect)
    channel.subscribe(frozenset({EventKind.RX}), received.append)
    panel.connect_button.click()
    try:
        qtbot.waitUntil(lambda: channel.state == ChannelState.OPEN)
        assert not transfer.called and calls
        if location:
            service.devices[kind] = cached_usb_scan(4).devices
            service.refresh()
            service.devices[kind] = initial
            service.refresh()
            assert panel.current_entry() and channel.state == ChannelState.OPEN
        for total in (1, 2):
            assert panel.usb_request.isEnabled()
            panel.usb_request.click()
            assert not panel.usb_request.isEnabled()

            def ready(expected: int = total) -> bool:
                return len(received) == expected and panel.usb_request.isEnabled()

            qtbot.waitUntil(ready)
            assert transfer.call_count == total
        assert all(isinstance(packet, Rx) and packet.data == b"data" for packet in received)
        assert gui not in calls
        service.errors[kind] = ("devices.error.scan_failed",)
        service.devices[kind] = ()
        service.refresh()
        assert panel.current_entry() and channel.state == ChannelState.OPEN
        panel.hide()
        expected_state = ChannelState.RECONNECTING if reconnect else ChannelState.CLOSED
        qtbot.waitUntil(lambda: channel.state == expected_state, timeout=2500)
        assert ChannelError("usb.error.missing") in errors
        assert not panel.usb_request.isEnabled()
        if reconnect:
            if location:
                # A replacement on the same port must not inherit the open session.
                dev.serial_number = "OTHER"
                service.devices[kind] = initial
                qtbot.waitUntil(lambda: usb.util.dispose_resources.call_count >= 2, timeout=3000)
                usb.util.claim_interface.assert_called_once()
                dev.serial_number = "ABC"
            service.devices[kind] = initial
            qtbot.waitUntil(
                lambda: channel.state == ChannelState.OPEN, timeout=5000 if location else 3000
            )
        assert transfer.call_count == 2
    finally:
        channel.close()
        qtbot.waitUntil(lambda: channel.state == ChannelState.CLOSED)
        panel.shutdown()
    if kind == ChannelKind.USB:
        if location:
            assert usb.util.dispose_resources.call_count >= 3
            assert usb.util.claim_interface.call_count == 2
        else:
            assert usb.util.dispose_resources.call_count == 1 + int(reconnect)
    else:
        assert hid_device.close.call_count == 1 + int(reconnect)


@pytest.mark.parametrize("missing", ["path", "backend"])
def test_no_fallback_to_unpinned_libusb(
    monkeypatch: pytest.MonkeyPatch, qtbot: QtBot, tmp_path: Path, missing: str
) -> None:
    from unittest.mock import MagicMock
    from unit.test_usb_transports import INFO
    from protobench import app, lazy

    module, usb, discovery = MagicMock(), MagicMock(), MagicMock()
    if missing == "path":
        module.get_library_path.return_value = None
    else:
        module.get_libusb1_backend.return_value = None
    discovery.scan.return_value = ScanResult(INFO.kind, (INFO,))
    monkeypatch.setattr(app, "build_discoveries", lambda *a, **kw: {INFO.kind: discovery})
    monkeypatch.setattr(lazy, "libusb_package", lambda: module)
    monkeypatch.setattr(lazy, "usb", lambda: usb)
    instance = QApplication.instance()
    assert isinstance(instance, QApplication)
    ctx = build(instance, tmp_path / "unavailable.ini")
    assert ctx.discovery and ctx.aliases
    ctx.discovery.stop()
    service = FakeService()
    service.devices[INFO.kind] = (INFO,)
    panel = ConnectionPanel(ctx, DiscoveryBridge(service, ctx.aliases))
    qtbot.addWidget(panel)
    panel.show()
    panel.set_kind(INFO.kind)
    service.refresh()
    panel.select(panel.entries()[0].identity)
    panel.connect_button.click()
    try:
        qtbot.waitUntil(lambda: ctx.t("usb.error.library") in panel.connect_reason.text())
        usb.core.find.assert_not_called()
        if missing == "path":
            module.get_libusb1_backend.assert_not_called()
    finally:
        panel.shutdown()


@pytest.mark.parametrize("seed", [126, 334, 828])
def test_impatient_edits_never_connect_or_select_a_missing_device(
    panel: ConnectionPanel, service: FakeService, seed: int
) -> None:
    from random import Random
    from unit.test_usb_transports import INFO, HID

    random = Random(seed)
    channel = panel.channel
    assert channel
    for _ in range(60):
        info = random.choice((INFO, HID))
        editor = panel.hid if info.kind == ChannelKind.HID else panel.usb
        match random.randrange(6):
            case 0:
                panel.set_kind(info.kind)
            case 1:
                editor.mode.setCurrentIndex(random.randrange(3))
            case 2:
                spin = random.choice(list(editor.spins.values()))
                spin.setValue(random.choice((spin.minimum(), spin.maximum())))
            case 3:
                service.devices[info.kind] = random.choice([(), (info,), (info, info)])
                service.refresh()
            case 4:
                if panel.entries():
                    panel.select(panel.entries()[0].identity)
            case _:
                panel.retry.enabled.click()
        QApplication.processEvents()
        assert channel.state == ChannelState.CLOSED
        if panel.connect_button.isEnabled():
            current = panel.current_entry()
            assert current and current.present and panel.draft()


@pytest.mark.parametrize("path_key", [True, False])
@pytest.mark.parametrize("gap", [True, False])
def test_usb_reused_path_requires_explicit_selection(
    panel: ConnectionPanel, service: FakeService, path_key: bool, gap: bool
) -> None:
    from dataclasses import replace
    from unit.test_usb_transports import HID
    from protobench.domain.devices import DeviceKey

    device = replace(HID, keys=(DeviceKey("path", HID.open_target),) if path_key else ())
    panel.set_kind(device.kind)
    service.devices[device.kind] = (device,)
    service.refresh()
    panel.select(panel.entries()[0].identity)
    assert panel.connect_button.isEnabled()
    if gap:
        service.devices[device.kind] = ()
        service.refresh()
    service.devices[device.kind] = (device if gap else replace(device, description="replacement"),)
    service.refresh()
    assert not panel.connect_button.isEnabled()
    assert panel.current_entry() is None
    panel.select(panel.entries()[0].identity)
    assert panel.connect_button.isEnabled()


def test_usb_location_survives_row_identity_changes(
    panel: ConnectionPanel, service: FakeService, ctx: UiContext
) -> None:
    from dataclasses import replace
    from unit.test_usb_transports import INFO
    from protobench.application.connection_profiles import ConnectionProfile
    from protobench.infrastructure.connection_json import encode_profile, decode_profile

    sibling = replace(INFO, keys=usb_keys(1, 2, serial="f", location="3-5"), open_target="usb:3-5")
    panel.set_kind(INFO.kind)
    service.devices[INFO.kind] = (INFO, sibling)
    service.refresh()
    panel.select(panel.entries()[0].identity)
    draft = panel.draft()
    assert draft and draft.device == INFO.keys[1]
    profile, _ = decode_profile(encode_profile(ConnectionProfile("Fixture", draft), "1.0.0.0"))
    service.devices[INFO.kind] = (INFO,)
    service.refresh()
    assert panel.draft() == draft and panel.connect_button.isEnabled()
    panel.apply_draft(profile.channel, None)
    assert panel.draft() == draft and panel.connect_button.isEnabled()
    for devices in [(sibling,), (INFO, INFO), (INFO, sibling)]:
        service.devices[INFO.kind] = devices
        service.refresh()
        assert panel.draft() == draft
        assert panel.connect_button.isEnabled() == (devices == (INFO, sibling))
    panel.connect_button.click()
    assert ctx.channel_kinds and panel.channel
    assert ctx.channel_kinds.device(panel.channel.session_id) == (draft, INFO)


@pytest.mark.parametrize("weak", [False, True])
def test_usb_visible_disconnect_logs_and_disables_request(
    panel: ConnectionPanel, service: FakeService, qtbot: QtBot, weak: bool
) -> None:
    from dataclasses import replace
    from unit.test_usb_transports import HID
    from protobench.application.exchange import Exchange

    info = replace(HID, keys=()) if weak else HID
    service.devices[info.kind] = (info,)
    panel.set_kind(info.kind)
    service.refresh()
    panel.select(panel.entries()[0].identity)
    panel.hid.mode.setCurrentIndex(2)
    channel = panel.channel
    assert channel
    log = Exchange("test")
    channel.delivery.observer = log.post
    panel.connect_button.click()
    qtbot.waitUntil(lambda: channel.state == ChannelState.OPEN)
    service.devices[info.kind] = ()
    service.refresh()
    qtbot.waitUntil(lambda: channel.state == ChannelState.CLOSED)
    assert not panel.usb_request.isEnabled()
    assert [r.event for r in log.since(0).records if r.error] == ["usb.error.missing"]
    service.devices[info.kind] = (info,)
    service.refresh()
    assert panel.connect_button.isEnabled() != weak
    if weak:
        panel.select(panel.entries()[0].identity)
    panel.connect_button.click()
    qtbot.waitUntil(lambda: channel.state == ChannelState.OPEN)
    panel.connect_button.click()
    qtbot.waitUntil(lambda: channel.state == ChannelState.CLOSED)


@pytest.mark.parametrize("active", [True, False])
def test_usb_location_retains_cache_evidence(
    panel: ConnectionPanel, service: FakeService, ctx: UiContext, qtbot: QtBot, active: bool
) -> None:
    from unit.test_usb_transports import cached_usb_scan
    from protobench.application.connection_profiles import ConnectionProfile
    from protobench.infrastructure.connection_json import encode_profile, decode_profile

    kind = ChannelKind.USB
    many = cached_usb_scan(4, 5).devices
    one = cached_usb_scan(4).devices

    def refresh(devices: tuple[DeviceInfo, ...]) -> None:
        service.devices[kind] = devices
        service.refresh()

    panel.set_kind(kind)
    refresh(many)
    panel.select(panel.entries()[0].identity)
    draft = panel.draft()
    assert (
        draft
        and draft.device
        and draft.device == many[0].keys[0]
        and draft.device.tier == "location"
    )
    profile, _ = decode_profile(encode_profile(ConnectionProfile("Port", draft), "1.0.0.0"))
    channel = panel.channel
    assert channel and ctx.channel_kinds
    if active:
        panel.connect_button.click()
        qtbot.waitUntil(lambda: channel.state == ChannelState.OPEN)
    refresh(one)
    entry = panel.current_entry()
    assert entry and entry.info == one[0] and entry.key != draft.device
    assert panel.draft() == draft
    if not active:
        assert panel.connect_button.isEnabled()
        panel.apply_draft(profile.channel, None)
        assert panel.draft() == draft and panel.connect_button.isEnabled()
    refresh(many)
    assert panel.current_entry() and panel.draft() == draft
    if active:
        assert channel.state == ChannelState.OPEN
    else:
        assert panel.connect_button.isEnabled()
        panel.connect_button.click()
        qtbot.waitUntil(lambda: channel.state == ChannelState.OPEN)
        snapshot = ctx.channel_kinds.device(channel.session_id)
        assert snapshot and snapshot[0] == draft
        assert snapshot[1].prop("serial_number") == "ABC"
        assert one[0].keys[0] in snapshot[1].keys
    refresh(cached_usb_scan(4, serial="Other").devices)
    qtbot.waitUntil(lambda: channel.state == ChannelState.CLOSED)
    assert not panel.connect_button.isEnabled()
    for conflict in (cached_usb_scan(4, 4), cached_usb_scan(5)):
        refresh(conflict.devices)
        assert panel.current_entry() is None
        assert not panel.connect_button.isEnabled()
        assert panel.draft() == draft


@pytest.mark.parametrize("scenario", ["panel", "worker", "conflict", "reselect"])
def test_usb_location_learned_after_open(
    scenario: str, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace
    from threading import Event
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from unit.test_usb_transports import generic, SETTINGS, cached_usb_scan
    from protobench import app, lazy
    from protobench.infrastructure.discovery.hid_hidapi import HidapiDiscovery
    from protobench.infrastructure.transports.native import claim_target

    kind = ChannelKind.USB
    service = FakeService()
    many, one = cached_usb_scan(4, 5), cached_usb_scan(4)
    service.devices[kind] = many.devices
    visible = scenario == "panel"
    settings = replace(SETTINGS, transfer="bulk" if visible else "control", detach=False)
    _, dev, usb = generic(settings, "win32")
    dev.serial_number = "AbC"

    def timeout(*args: object, **kwargs: object) -> None:
        Event().wait(0.01)
        raise TimeoutError

    dev.read.side_effect = timeout

    def scan() -> ScanResult:
        return ScanResult(kind, service.devices[kind])

    monkeypatch.setattr(app, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(
        app, "build_discoveries", lambda *a, **kw: {kind: SimpleNamespace(scan=scan)}
    )
    monkeypatch.setattr(lazy, "usb", lambda: usb)
    monkeypatch.setattr(lazy, "libusb_package", MagicMock())
    application = QApplication.instance()
    assert isinstance(application, QApplication)
    ctx = build(application, tmp_path / "usb.ini")
    assert ctx.discovery and ctx.aliases and ctx.channel_kinds
    ctx.discovery.stop()
    panel = ConnectionPanel(ctx, DiscoveryBridge(service, ctx.aliases), platform="win32")
    qtbot.addWidget(panel)
    panel.show()
    panel.set_kind(kind)
    service.refresh()
    panel.select(panel.entries()[0].identity)
    panel.usb.restore(settings)
    channel = panel.channel
    assert channel
    panel.connect_button.click()
    try:
        qtbot.waitUntil(lambda: channel.state == ChannelState.OPEN)
        usb.util.claim_interface.assert_called_once()
        if not visible:
            panel.hide()
        service.devices[kind] = one.devices
        if visible:
            service.refresh()
        else:
            location = ctx.channel_kinds.usb_location(channel.session_id)
            assert location
            qtbot.waitUntil(lambda: location.info.prop("serial_number") == "ABC", timeout=3000)
        service.devices[kind] = many.devices
        panel.show()
        service.refresh()
        assert channel.state == ChannelState.OPEN
        if visible:
            hid = HidapiDiscovery.describe(
                dict(
                    path=b"hid#fixture", vendor_id=1, product_id=2, serial_number="AbC", bus_type=1
                )
            )
            other = claim_target(hid, ScanResult(hid.kind, (hid,)), platform="win32")
            if other:
                other.release()
            assert other is None
        panel.connect_button.click()
        qtbot.waitUntil(lambda: channel.state == ChannelState.CLOSED)
        dev.serial_number = "OTHER"
        if scenario == "conflict":
            service.devices[kind] = cached_usb_scan(4, serial="OTHER").devices
            service.refresh()
            assert not panel.current_entry() and not panel.connect_button.isEnabled()
            service.devices[kind] = one.devices
            service.refresh()
            assert panel.current_entry() and panel.connect_button.isEnabled()
            dev.serial_number = "ABC"
        elif scenario == "reselect":
            panel.select(panel.entries()[0].identity)
        else:
            panel.reconnect()
            qtbot.waitUntil(
                lambda: (
                    usb.util.claim_interface.call_count == 2
                    or usb.util.dispose_resources.call_count == 2
                )
            )
            usb.util.claim_interface.assert_called_once()
            qtbot.waitUntil(lambda: channel.state == ChannelState.CLOSED)
            dev.serial_number = "ABC"
        panel.reconnect()
        qtbot.waitUntil(lambda: channel.state == ChannelState.OPEN)
        assert usb.util.claim_interface.call_count == 2
    finally:
        channel.close()
        qtbot.waitUntil(lambda: channel.state == ChannelState.CLOSED)
        panel.shutdown()


def test_ethernet_explicit_connect(
    panel: ConnectionPanel, service: FakeService, ctx: UiContext
) -> None:
    from protobench.application.connection_profiles import ChannelDraft
    from protobench.domain.ethernet import EthernetSettings

    mac = "00:10:20:30:40:50"
    kind = ChannelKind.ETHERNET
    device = DeviceInfo(
        kind,
        network_keys(mac, "test0"),
        "test0",
        "test0",
        properties=(Prop("identity", "mac", mac, "fake"),),
    )
    service.devices[kind] = (device,)
    panel.set_kind(kind)
    service.refresh()
    assert not panel.connect_button.isEnabled()
    draft = ChannelDraft(EthernetSettings(destination="02:00:00:00:00:01"), device=device.keys[0])
    panel.apply_draft(draft, None)
    service.refresh()
    assert panel.draft() == draft
    assert panel.channel and panel.channel.state is ChannelState.CLOSED
    assert panel.connect_button.isEnabled()
    panel.connect_button.click()
    assert ctx.channel_kinds and ctx.channel_kinds.device(panel.channel.session_id) == (
        draft,
        device,
    )
    assert not panel.ethernet.isEnabled()


def test_ethernet_fields_and_access(
    panel: ConnectionPanel, ctx: UiContext, service: FakeService
) -> None:
    from PySide6.QtWidgets import QCheckBox, QSpinBox, QLineEdit
    from protobench.domain.transport import ChannelError
    from protobench.application.transport.ethernet_settings import EthernetSettingsFacade
    from protobench.domain.ethernet import EthernetSettings

    kind = ChannelKind.ETHERNET
    mac = "00:10:20:30:40:50"
    peer = "02:00:00:00:00:01"
    value = EthernetSettings(
        peer, mac, 0x8033, True, 10, 7, False, peer, True, False, "ether proto 0x8100"
    )
    device = DeviceInfo(
        kind,
        network_keys(mac, "test0"),
        "test0",
        "test0",
        properties=(Prop("identity", "mac", mac, "fake"),),
    )
    service.devices[kind] = (device,)
    panel.set_kind(kind)
    service.refresh()
    assert not panel.current_entry()
    panel.select(panel.entries()[0].identity)
    editor = panel.ethernet
    assert not editor.fields["priority"].isEnabled()
    for name, field in editor.fields.items():
        target = getattr(value, name)
        if isinstance(field, QLineEdit):
            field.setText(target)
        elif isinstance(field, QSpinBox):
            assert field.isEnabled()
            field.setValue(target)
        else:
            assert isinstance(field, QCheckBox)
            field.setChecked(target)
    assert panel.connect_button.isEnabled() and editor.value() == value
    assert EthernetSettingsFacade(ctx.settings).load() == value
    bpf = editor.fields["bpf"]
    assert isinstance(bpf, QLineEdit)
    bpf.setText("host remote")
    assert not panel.connect_button.isEnabled() and panel.draft() is None
    bpf.setText("")
    panel._on_channel_event(ChannelError("ethernet.error.win32"))
    assert editor.banner.isVisible() and not panel.connect_button.isEnabled()
    for locale in ("en", "ru"):
        ctx.translator.set_language(locale)
        panel.retranslate()
        assert editor.banner.text() == ctx.t("ethernet.error.win32")
        assert editor.labels["source"].text() == ctx.t("ethernet.field.source")
        editor.copy.click()
        assert QApplication.clipboard().text() == editor.banner.text()
    panel.refresh_button.click()
    assert panel.connect_button.isEnabled() and editor.banner.isHidden()
    service.devices[kind] = (
        DeviceInfo(kind, network_keys("00:10:20:30:40:52", "test0"), "test0", "test0"),
    )
    service.refresh()
    assert not panel.current_entry() and not panel.connect_button.isEnabled()


def test_ethernet_composition_stuck_close(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from threading import Event, current_thread, main_thread
    from unittest.mock import Mock
    import time
    from protobench import app as root
    from protobench.application.connection_profiles import ChannelDraft
    from protobench.domain.ethernet import EthernetSettings
    from protobench.infrastructure.transports.ethernet import EthernetBackend

    mac = "00:10:20:30:40:50"
    kind = ChannelKind.ETHERNET
    info = DeviceInfo(
        kind,
        network_keys(mac, "test0"),
        "test0",
        "test0",
        properties=(Prop("identity", "mac", mac, "fake"),),
    )
    scan = Mock()
    scan.scan.return_value = ScanResult(kind, (info,))
    monkeypatch.setattr(root, "build_discoveries", Mock(return_value={kind: scan}))
    started, release, closed = Event(), Event(), Event()
    driver = Mock()

    def read(timeout: float) -> None:
        assert current_thread() != main_thread()
        started.set()
        release.wait(4)

    driver.receive.side_effect = read
    driver.close.side_effect = closed.set

    def fake(
        value: EthernetSettings, device: DeviceInfo, key: object, lookup: object, platform: str
    ) -> EthernetBackend:
        assert current_thread() != main_thread()
        assert lookup == scan.scan and device == info and key == info.keys[0]
        return EthernetBackend(
            value, device, device.keys[0], scan.scan, platform, Mock(return_value=driver)
        )

    monkeypatch.setattr(root, "EthernetBackend", fake)
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = build(app, tmp_path / "channel.ini")
    assert ctx.channel_sessions and ctx.channel_kinds
    session = ctx.channel_sessions("device")
    ctx.channel_kinds.set("device", kind)
    value = EthernetSettings(destination="02:00:00:00:00:01")
    ctx.channel_kinds.set_device("device", ChannelDraft(value, device=info.keys[0]), info)
    try:
        session.open()
        assert started.wait(2)
        session.drain_control()
        assert session.state == ChannelState.OPEN
        before = time.monotonic()
        session.close()
        assert time.monotonic() - before < 0.5
    finally:
        release.set()
        assert closed.wait(2)
        qtbot.waitUntil(
            lambda: bool(session.drain_control()) or session.state == ChannelState.CLOSED
        )
        assert ctx.discovery and ctx.discovery.stop()


def _ethernet_info(name: str = "test0", mac: str = "00:10:20:30:40:50") -> DeviceInfo:
    return DeviceInfo(
        ChannelKind.ETHERNET,
        network_keys(mac, name),
        name,
        name,
        properties=(Prop("identity", "mac", mac, "fake"),),
    )


def test_ethernet_identity_refresh(
    panel: ConnectionPanel, service: FakeService, ctx: UiContext
) -> None:
    from protobench.application.connection_profiles import (
        ChannelDraft,
        ConnectionProfile,
        ProfileEntry,
    )
    from protobench.domain.ethernet import EthernetSettings

    a, b = _ethernet_info(), _ethernet_info("test1")
    kind = a.kind
    service.devices[kind] = (a, b)
    panel.set_kind(kind)
    service.refresh()
    key = a.keys[-1]
    assert key.tier == "os_id"
    draft = ChannelDraft(EthernetSettings(destination="02:00:00:00:00:01"), device=key)
    saved = ProfileEntry(Path("device.json"), ConnectionProfile("Device", draft), False, 0)
    panel.apply_draft(draft, saved)
    assert panel.connect_button.isEnabled()
    for options in ((a,), (a, a), (), (b,), (a,), (_ethernet_info(mac="00:10:20:30:40:52"),), (a,)):
        service.devices[kind] = options
        service.refresh()
        assert panel.connect_button.isEnabled() == (options == (a,))
        assert panel.draft() == draft and not panel.modified()
    panel.apply_draft(draft, saved)
    service.refresh()
    assert panel.connect_button.isEnabled() and panel.device_combo.currentIndex() >= 0
    assert panel.channel and panel.channel.state == ChannelState.CLOSED
    panel.connect_button.click()
    assert ctx.channel_kinds and ctx.channel_kinds.device(panel.channel.session_id) == (draft, a)


def test_ethernet_help_and_selection(
    panel: ConnectionPanel, service: FakeService, ctx: UiContext
) -> None:
    from PySide6.QtWidgets import QCheckBox, QLineEdit
    from protobench.domain.transport import ChannelError

    a, b = _ethernet_info(), _ethernet_info("test1", "00:10:20:30:40:52")
    service.devices[a.kind] = (a, b)
    panel.set_kind(a.kind)
    service.refresh()
    editor = panel.ethernet
    vlan = editor.fields["vlan"]
    assert isinstance(vlan, QCheckBox)
    for lang in ("en", "ru"):
        ctx.translator.set_language(lang)
        panel.retranslate()
        assert panel.about_name.text() == ctx.t("ethernet.choose") == panel.connect_reason.text()
        for name, control in editor.fields.items():
            assert control.accessibleName() == ctx.t("ethernet.field." + name)
            assert control.toolTip() and ctx.t("ethernet.help." + name) in control.toolTip()
            if isinstance(control, QLineEdit):
                assert control.toolTip() != control.placeholderText()
        assert editor.vlan_help.isVisible()
        assert editor.vlan_help.text() == ctx.t("ethernet.enable_vlan")
        assert editor.vlan_help.text() in editor.fields["vlan_id"].toolTip()
        vlan.click()
        assert editor.vlan_help.isHidden()
        assert editor.fields["priority"].toolTip() == ctx.t("ethernet.help.priority")
        vlan.click()
    destination = editor.fields["destination"]
    assert isinstance(destination, QLineEdit)
    panel._on_device(0)
    destination.setText(a.prop("mac"))
    assert panel.connect_reason.text() == ctx.t("ethernet.error.self")
    destination.setText("02:00:00:00:00:01")
    panel._on_channel_event(ChannelError("ethernet.error.win32"))
    service.refresh()
    assert editor.banner.isVisible() and not panel.connect_button.isEnabled()
    panel._on_device(1)
    assert editor.banner.isHidden() and panel.connect_button.isEnabled()


@pytest.mark.parametrize("retry", [True, False])
def test_ethernet_idle_loss(
    qtbot: QtBot, ctx: UiContext, service: FakeService, book: AliasBook, retry: bool
) -> None:
    from unittest.mock import Mock
    from threading import Event
    from protobench.application.connection_profiles import ChannelDraft, Retry
    from protobench.application.transport.ports import WorkerBinding
    from protobench.application.exchange import Exchange
    from protobench.domain.ethernet import EthernetSettings
    from protobench.infrastructure.transports.ethernet import EthernetBackend
    from protobench.infrastructure.transports.worker import ChannelWorker, ReconnectPolicy

    a, b = _ethernet_info(), _ethernet_info("test1", "00:10:20:30:40:52")
    kind = a.kind
    clock = PerfCounterClock()
    driver = Mock()
    driver.receive.side_effect = lambda timeout: Event().wait(timeout) or None
    factory = Mock(return_value=driver)
    value = EthernetSettings(destination="02:00:00:00:00:01")
    snapshot = ScanResult(kind, (a,))

    def bind(delivery: SessionDelivery) -> WorkerBinding:
        def make() -> EthernetBackend:
            return EthernetBackend(value, a, a.keys[0], lambda: snapshot, "linux", factory)

        return WorkerBinding(
            ChannelWorker(make, delivery, clock, reconnect=ReconnectPolicy(20_000_000, 50_000_000)),
            auto_reconnect=retry,
        )

    session = ChannelSession("adapter", bind, clock)
    exchange = Exchange("adapter")
    exchange.configure(kind, False)
    session.delivery.observer = exchange.post
    panel = ConnectionPanel(ctx, DiscoveryBridge(service, book), channel_session=session)
    qtbot.addWidget(panel)
    panel.show()
    panel.set_kind(kind)
    service.devices[kind] = (a,)
    service.refresh()
    panel.apply_draft(ChannelDraft(value, Retry(retry), a.keys[0]), None)
    try:
        panel.connect_button.click()
        qtbot.waitUntil(lambda: session.state == ChannelState.OPEN)
        service.devices[kind] = (b,)
        service.errors[kind] = ("devices.warning.no_access",)
        service.refresh()
        assert session.state.value == "open"
        current = panel.current_entry()
        assert current and current.present
        service.errors.clear()
        snapshot = ScanResult(kind, (b,))
        service.refresh()
        assert session.state == (ChannelState.RECONNECTING if retry else ChannelState.CLOSING)
        qtbot.waitUntil(lambda: driver.close.call_count == 1)
        assert any(r.event == "ethernet.error.missing" for r in exchange.since(0).records)
        for _ in range(3):
            service.refresh()
        assert factory.call_count == 1
        snapshot = ScanResult(kind, (a, b))
        service.devices[kind] = (a, b)
        service.refresh()
        qtbot.waitUntil(
            lambda: session.state == (ChannelState.OPEN if retry else ChannelState.CLOSED)
        )
        assert factory.call_count == 1 + int(retry)
        assert all(call.args[1] == a for call in factory.call_args_list)
        driver.send.assert_not_called()
    finally:
        session.close()
        qtbot.waitUntil(lambda: session.state == ChannelState.CLOSED)


@pytest.mark.parametrize("kind", [ChannelKind.USB, ChannelKind.HID])
def test_device_hints_switch_without_reusing_a_selection(
    panel: ConnectionPanel, service: FakeService, ctx: UiContext, kind: ChannelKind
) -> None:
    from dataclasses import replace
    from protobench.application.protocol_editor import Draft, Row

    adapter = _ethernet_info()
    device = replace(ftdi(), kind=kind, warnings=())
    service.devices.update({adapter.kind: (adapter,), kind: (device,)})
    settings = {"report": "feature"} if kind == ChannelKind.HID else {"transfer": "control"}
    hints = [
        {"id": "device", "kind": kind.value, "settings": settings},
        {"id": "adapter", "kind": "ethernet", "settings": {"destination": "02:00:00:00:00:01"}},
    ]
    draft = Draft.new("Demo", "0.1.0.0").change(Row(), "channels", hints)
    files = ctx.protocol_files()
    for key, info in (("device", device), ("adapter", adapter), ("device", device)):
        hint = files.hint(draft, key)
        panel.apply_draft(hint, None)
        service.refresh()
        assert panel.draft() == hint and panel.current_entry() is None
        assert not panel.connect_button.isEnabled()
        assert panel.usb_request.isVisible() == (info.kind == kind)
        assert panel.ethernet.isVisible() == (info.kind == adapter.kind)
        panel.select(panel.entries()[0].identity)
        assert service.listener
        other = device if info == adapter else adapter
        service.listener(ScanResult(other.kind, ()))
        assert panel.draft() == replace(hint, device=info.keys[0])
        assert panel.connect_button.isEnabled()
        assert panel.channel and panel.channel.state == ChannelState.CLOSED


def _remember_serial_path(panel: ConnectionPanel, path: str) -> None:
    panel.set_kind(SERIAL)
    panel.endpoint.setText(path)
    QTest.keyClick(panel.endpoint, Qt.Key.Key_Return)
    entry = panel.current_entry()
    assert entry and entry.info and entry.info.open_target == path


@pytest.mark.parametrize("kind", [ChannelKind.HID, ChannelKind.ETHERNET])
def test_late_serial_scan_preserves_device_selection(
    panel: ConnectionPanel, service: FakeService, kind: ChannelKind
) -> None:
    from unit.test_usb_transports import HID
    from protobench.application.connection_profiles import ChannelDraft
    from protobench.domain.ethernet import EthernetSettings
    from protobench.domain.usb import HidSettings

    device = HID if kind == ChannelKind.HID else _ethernet_info()
    _remember_serial_path(panel, device.open_target)
    service.devices[kind] = (device,)
    settings = (
        HidSettings()
        if kind == ChannelKind.HID
        else EthernetSettings(destination="02:00:00:00:00:01")
    )
    draft = ChannelDraft(settings, device=device.keys[0])
    panel.apply_draft(draft, None)
    service.refresh()
    selected = panel.current_entry()
    assert selected and selected.info == device and panel.connect_button.isEnabled()
    assert service.listener
    service.listener(ScanResult(SERIAL))
    assert panel.current_entry() == selected
    assert panel.draft() == draft and panel.connect_button.isEnabled()


@pytest.mark.parametrize("path_key", [False, True])
def test_late_serial_scan_keeps_transient_hid_open(
    panel: ConnectionPanel, service: FakeService, qtbot: QtBot, path_key: bool
) -> None:
    from dataclasses import replace
    from unit.test_usb_transports import HID
    from protobench.domain.devices import DeviceKey

    device = replace(HID, keys=(DeviceKey("path", HID.open_target),) if path_key else ())
    _remember_serial_path(panel, device.open_target)
    service.devices[device.kind] = (device,)
    panel.set_kind(device.kind)
    service.refresh()
    panel.select(panel.entries()[0].identity)
    channel = panel.channel
    assert channel and service.listener
    panel.connect_button.click()
    try:
        qtbot.waitUntil(lambda: channel.state == ChannelState.OPEN)
        service.listener(ScanResult(SERIAL))
        service.refresh()
        assert channel.state == ChannelState.OPEN
        service.devices[device.kind] = ()
        service.refresh()
        qtbot.waitUntil(lambda: channel.state == ChannelState.CLOSED)
    finally:
        channel.close()
        qtbot.waitUntil(lambda: channel.state == ChannelState.CLOSED)
