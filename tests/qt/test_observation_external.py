"""Explicit device selection and offline fallback for external inputs."""

from collections.abc import Callable
from dataclasses import replace
from threading import Event
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QWidget
from pytestqt.qtbot import QtBot

from protobench.application.observation_external import External, Request
from protobench.application.exchange import Record
from protobench.application.observation import Source
from protobench.domain.devices import ChannelKind, ScanResult
from protobench.infrastructure.observation_windows import identify
from protobench.presentation.connection.connection_panel import ConnectionPanel
from protobench.presentation.context import UiContext
from protobench.presentation.observation import ObservationWindow
from protobench.presentation.observation_inputs import InputDialog
from qt.layout_probe import clipped_widgets
from unit.test_observation_windows import info

pytestmark = pytest.mark.qt
METER = Source("dev", "Meter", manufacturer="Lab", address="1:2")
OTHER = Source("COM3", "COM3")


def _run(config: Request, emit: Callable[[Record], None], stopped: Event) -> None:
    emit(Record("", 1, 1, 1, ChannelKind.USB, "event", event="observation.ready"))
    emit(Record("", 2, 2, 2, ChannelKind.USB, "rx", b"abc"))
    stopped.wait(5)


def test_external_select_filter_and_tap_confirmation(qtbot: QtBot, ui_ctx: UiContext) -> None:
    app = External(lambda mode: (METER, OTHER), _run)
    dialog = InputDialog(ui_ctx, app, {"COM3"})
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.first.count() == 2)
    assert not dialog.start.isEnabled()
    dialog.search.setText("lab")
    assert dialog.first.count() == 1
    dialog.first.setCurrentIndex(0)
    assert dialog.start.isEnabled()
    dialog.mode.setCurrentIndex(dialog.mode.findData("tap"))
    qtbot.waitUntil(lambda: dialog.first.count() == 1)
    assert dialog.first.findData("COM3") == -1
    dialog.first.setCurrentIndex(0)
    assert not dialog.start.isEnabled()
    dialog.confirm.setChecked(True)
    assert dialog.start.isEnabled()
    assert dialog.request().second is None
    dialog.close()


@pytest.mark.parametrize("kind", list(ChannelKind))
def test_interface_picker_follows_channel_without_selecting_a_device(
    qtbot: QtBot, ui_ctx: UiContext, kind: ChannelKind
) -> None:
    modes: list[str] = []

    def choices(mode: str) -> tuple[Source, ...]:
        modes.append(mode)
        return (METER,)

    dialog = InputDialog(ui_ctx, External(choices, _run), set(), kind=kind)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.first.count() == 1)
    expected = {ChannelKind.SERIAL: "tap", ChannelKind.HID: "usb"}.get(kind, kind.value)
    assert modes == [expected]
    assert dialog.first.currentIndex() == -1 and not dialog.start.isEnabled()
    dialog.close()


@pytest.mark.parametrize("theme", ("light", "dark"))
def test_input_dialog_fits_after_switching_modes_and_languages(
    qtbot: QtBot, ui_ctx: UiContext, theme: str
) -> None:
    ui_ctx.themes.apply(theme)
    ui_ctx.translator.set_language("ru")
    parent = QWidget()
    qtbot.addWidget(parent)
    parent.show()
    dialog = InputDialog(ui_ctx, External(lambda mode: (METER, OTHER), _run), {"COM3"}, parent)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(dialog.refresh.isEnabled)
    assert dialog.height() <= max(dialog.sizeHint().height(), dialog.heightForWidth(dialog.width()))

    def assert_form_fits() -> None:
        minimum = dialog.minimumSizeHint()
        needed = dialog.heightForWidth(dialog.width())
        state = (
            dialog.mode.currentData(),
            ui_ctx.translator.language,
            dialog.size(),
            minimum,
            needed,
        )
        assert dialog.width() == max(minimum.width(), dialog.minimumWidth()), state
        assert dialog.height() >= max(needed, dialog.minimumHeight()), state
        assert not clipped_widgets(dialog)
        for name, field in (
            ("mode", dialog.mode),
            ("search", dialog.search),
            ("first", dialog.first),
            ("second", dialog.second),
            ("peer", dialog.peer),
            ("vendor", dialog.vendor),
            ("framing", dialog.framing),
            ("number", dialog.number),
        ):
            if field.isVisible():
                assert field.height() >= field.minimumSizeHint().height(), (
                    *state,
                    name,
                    field.height(),
                    field.minimumSizeHint(),
                )

    for mode in ("tap", "tcp_client", "tcp_server", "udp", "ethernet", "usb"):
        dialog.mode.setCurrentIndex(dialog.mode.findData(mode))
        qtbot.waitUntil(dialog.refresh.isEnabled)
        dialog.search.setText("COM3" if mode == "tap" else "no match")
        for language in ("ru", "en", "ru"):
            ui_ctx.translator.set_language(language)
            QApplication.processEvents()
            assert dialog.mode.currentData() == mode
            dialog.resize(dialog.minimumSizeHint())
            QApplication.processEvents()
            # X11 can deliver the new width and the height for wrapped text separately.
            qtbot.waitUntil(assert_form_fits)
    dialog.close()


def test_no_driver_offers_file_review(qtbot: QtBot, ui_ctx: UiContext) -> None:
    def missing(mode: str) -> tuple[Source, ...]:
        raise FileNotFoundError

    dialog = InputDialog(ui_ctx, External(missing, _run), set())
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.status.text() == ui_ctx.t("observation.usb_driver"))
    assert not dialog.start.isEnabled()
    dialog.close()


def test_external_dump_restart_and_disconnect(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path
) -> None:
    ui_ctx.external = External(lambda mode: (METER,), _run)
    window = ObservationWindow(ui_ctx, lambda: [], "")
    qtbot.addWidget(window)
    window.show()
    window.attach(Request("usb", METER))
    qtbot.waitUntil(lambda: window.model.rowCount() == 2)
    assert window.model.rows[-1].session == "dev" and window.live
    window.refresh()
    assert window.live
    window.record_to(tmp_path / "meter.pbtrace")
    window.start.click()
    qtbot.waitUntil(lambda: not window.live and not window.writing)
    window.close()


@pytest.mark.parametrize("language", ("ru", "en"))
def test_input_search_uses_the_device_fields_and_keeps_selection_explicit(
    qtbot: QtBot, ui_ctx: UiContext, language: str
) -> None:
    ui_ctx.translator.set_language(language)
    device = Source("probe", "Probe", "Acme", "DMM", "0403", "A1B2", "Z19", "1-2", "HID")
    modes: list[str] = []

    def choices(mode: str) -> tuple[Source, ...]:
        modes.append(mode)
        return device, METER

    dialog = InputDialog(ui_ctx, External(choices, _run), set(), kind=ChannelKind.HID)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(dialog.refresh.isEnabled)
    assert dialog.first.count() == 2
    for term in ("0403:a1b2", "0403/A1B2", "dmm", "Acme", "Z19", "1-2", "hid"):
        dialog.search.setText(term)
        assert dialog.first.count() == 1
        assert "0403:A1B2" in dialog.first.itemText(0)
        assert "DMM" in dialog.first.itemText(0)
        assert dialog.first.currentIndex() == -1 and not dialog.start.isEnabled()
        dialog.first.setCurrentIndex(0)
        assert dialog.request().first == device

    dialog.search.setText("absent")
    assert not dialog.first.count() and not dialog.start.isEnabled()
    assert dialog.status.text() == ui_ctx.t("observation.no_match")
    dialog.search.clear()
    assert dialog.first.count() == 2 and not dialog.start.isEnabled()
    assert dialog.availability.text() == ui_ctx.t("observation.available", shown=2, total=2)
    assert modes == ["usb"]
    dialog.close()


def test_connection_and_observation_count_the_same_usb_inventory_differently(
    qtbot: QtBot, ui_ctx: UiContext
) -> None:
    meter, hub = info(), info("09/00/00")
    hub = replace(
        hub,
        system_name="Hub",
        properties=tuple(
            replace(p, value="4") if p.key == "address" else p for p in hub.properties
        ),
    )
    scan = ScanResult(ChannelKind.USB, (meter, hub))
    sources = identify({"bus": (3, 4)}, scan.devices, ())
    assert ConnectionPanel._type_device_count(scan.kind, scan) == 2
    dialog = InputDialog(ui_ctx, External(lambda mode: sources, _run), set())
    qtbot.addWidget(dialog)
    qtbot.waitUntil(dialog.refresh.isEnabled)
    assert dialog.first.count() == 1
    assert meter.system_name in dialog.first.itemText(0)
    assert hub.system_name not in dialog.first.itemText(0)
    dialog.first.setCurrentIndex(0)
    ui_ctx.translator.set_language("ru")
    assert dialog.hint.text() == ui_ctx.t("observation.usb_hint")
    assert dialog.availability.text() == ui_ctx.t("observation.available", shown=1, total=1)
    assert dialog.start.isEnabled() and dialog.request().first == sources[0]
    dialog.close()


@pytest.mark.parametrize(
    ("kind", "message"),
    (
        (ChannelKind.USB, "observation.no_devices"),
        (ChannelKind.UDP, "observation.no_interfaces"),
        (ChannelKind.SERIAL, "observation.no_ports"),
    ),
)
def test_empty_input_list_explains_the_selected_mode(
    qtbot: QtBot, ui_ctx: UiContext, kind: ChannelKind, message: str
) -> None:
    dialog = InputDialog(ui_ctx, External(lambda mode: (), _run), set(), kind=kind)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(dialog.refresh.isEnabled)
    dialog.search.setText("anything")
    assert dialog.status.text() == ui_ctx.t(message)
    assert not dialog.start.isEnabled()
    dialog.close()


@pytest.mark.parametrize("language", ("en", "ru"))
def test_tap_reports_reserved_ports_without_offering_them(
    qtbot: QtBot, ui_ctx: UiContext, language: str
) -> None:
    ui_ctx.translator.set_language(language)
    inputs: tuple[Source, ...] = (OTHER, Source("COM7", "COM7"))
    dialog = InputDialog(
        ui_ctx, External(lambda mode: inputs, _run), {"COM3", "COM9"}, kind=ChannelKind.SERIAL
    )
    qtbot.addWidget(dialog)
    qtbot.waitUntil(dialog.refresh.isEnabled)
    assert dialog.first.count() == 1 and dialog.first.itemData(0) == "COM7"
    assert dialog.second.findData("COM3") == -1
    assert ui_ctx.t("observation.reserved", count=1) in dialog.availability.text()
    dialog.search.setText("COM3")
    assert not dialog.first.count() and not dialog.second.count()
    assert dialog.status.text() == ui_ctx.t("observation.occupied")
    dialog.confirm.setChecked(True)
    assert not dialog.start.isEnabled()
    dialog.search.setText("COM9")
    assert dialog.status.text() == ui_ctx.t("observation.no_match")
    inputs = (OTHER,)
    dialog.search.clear()
    dialog.refresh.click()
    qtbot.waitUntil(dialog.refresh.isEnabled)
    assert dialog.status.text() == ui_ctx.t("observation.occupied")
    assert not dialog.start.isEnabled() and not dialog.confirm.isChecked()
    dialog.close()
