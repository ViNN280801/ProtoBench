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
