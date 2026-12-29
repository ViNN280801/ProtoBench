"""Embedded catalog interactions are local until explicit application."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QComboBox, QTabBar, QToolButton, QWidget
from pytestqt.qtbot import QtBot

from protobench.application.connection_profiles import ChannelDraft
from protobench.application.device_catalog import CatalogDevice
from protobench.application.library_programs import LibraryProgramEntry, ProgramLibraryItem
from protobench.application.protocol_editor import LibraryEntry
from protobench.domain.devices import ChannelKind, DeviceInfo, DeviceKey, ScanResult
from protobench.domain.model.experiment import ExperimentDocument
from protobench.domain.serial import SerialSettings
from protobench.presentation.connection.device_catalog import DeviceCatalog
from protobench.presentation.context import UiContext
from qt.layout_probe import clipped_widgets
from qt.test_device_catalog import _test_png

pytestmark = pytest.mark.qt


@pytest.fixture
def embedded(qtbot: QtBot, ui_ctx: UiContext) -> Iterator[DeviceCatalog]:
    ui_ctx.themes.apply("lagoon")
    parent = QWidget()
    parent.resize(1140, 570)
    qtbot.addWidget(parent)
    parent.show()
    entries = []
    for slug in ("refractometer", "spectrofluorimeter", "pump", "custom"):
        entry = LibraryEntry(slug, "1", "", slug, slug, _test_png("#009988"))
        example = ProgramLibraryItem(
            LibraryProgramEntry(slug, "1", "", slug),
            ExperimentDocument(id=slug, name="Measure", app_version=ui_ctx.version),
            "",
        )
        entries.append(
            CatalogDevice(
                entry,
                slug.title(),
                "",
                10,
                (("wire", ChannelDraft(SerialSettings())),),
                (example, replace(example, model=replace(example.model, name="Check"))),
            )
        )
    page = DeviceCatalog(ui_ctx, tuple(entries), parent, embedded=True)
    page.resize(parent.size())
    page.show()
    QApplication.processEvents()
    yield page


def test_card_grid_settles_near_scroll_boundary(embedded: DeviceCatalog) -> None:
    view = embedded.devices
    line = view.fontMetrics().lineSpacing()
    # Four cards fit two rows in the full width, but not after a scrollbar
    # appears if their size is based on the previous viewport.
    for rows in (2, 1, 2):
        view.setFixedSize(26 * line, (10 * rows + 2) * line)
        for _ in range(8):
            QApplication.processEvents()
        widths = []
        for _ in range(12):
            QApplication.processEvents()
            widths.append(view.viewport().width())
        assert len(set(widths)) == 1
        assert view.verticalScrollBar().isVisible() == (rows == 1)
        last = view.visualItemRect(view.item(3))
        assert last.right() < view.viewport().width()
        if rows == 2:
            assert last.bottom() < view.viewport().height()


def test_inline_filters_combine_and_clear(embedded: DeviceCatalog, ui_ctx: UiContext) -> None:
    assert not embedded.isWindow()
    assert not embedded.apply_button.isVisible()
    assert embedded.reset_button.isVisible()
    groups = embedded.findChild(QTabBar, "searchModes")
    icon = embedded.findChild(QToolButton, "class_pump")
    assert groups is not None and icon is not None and icon.isVisible()
    assert embedded.devices.count() == 4
    groups.setCurrentIndex(1)
    assert embedded.devices.count() == 1 and embedded.name.text() == "Refractometer"
    icon.click()
    assert groups.currentIndex() == 0
    assert embedded.category.currentData() == "pump" and embedded.name.text() == "Pump"
    groups.setCurrentIndex(2)
    assert not icon.isChecked() and not embedded.category.currentData()
    assert embedded.name.text() == "Spectrofluorimeter"
    groups.setCurrentIndex(0)
    icon.click()
    icon.click()
    assert embedded.devices.count() == 4
    states: list[bool] = []
    embedded.availability_changed.connect(states.append)
    embedded.search.setText("missing")
    assert states.pop() is False and embedded.none_found.isVisible()
    embedded.apply_embedded()
    assert embedded.selection is None
    embedded.search.setText("custom")
    assert states.pop() and embedded.name.text() == "Custom"
    ui_ctx.translator.set_language("ru")
    assert groups.tabText(2) == ui_ctx.t("catalog_page.analyzers")
    for width in (1120, 802, 710):
        embedded.resize(width, 440)
        QApplication.processEvents()
        assert not clipped_widgets(embedded)


def test_inline_program_and_parameters_only_staged(embedded: DeviceCatalog, qtbot: QtBot) -> None:
    assert not embedded.bits.isVisible()
    toggle = embedded.findChild(QToolButton, "catalog_parameters")
    first = embedded.findChild(QToolButton, "catalog_example_1")
    second = embedded.findChild(QToolButton, "catalog_example_2")
    assert first is not None and second is not None and toggle is not None
    first.click()
    assert embedded.program.currentIndex() == 1
    second.click()
    assert not first.isChecked() and embedded.program.currentIndex() == 2
    second.click()
    assert not embedded.program.currentIndex()
    QTest.keyClick(first, Qt.Key.Key_Space)
    assert first.isChecked()
    toggle.click()
    assert embedded.bits.isVisible()
    embedded.bits.setCurrentText("7")
    embedded.reset_button.click()
    assert embedded.bits.currentText() == "8"
    embedded.baud.setCurrentText("0")
    embedded.apply_embedded()
    assert embedded.problem.isVisible() and not embedded.result()
    embedded.baud.setCurrentText("9600")
    with qtbot.waitSignal(embedded.accepted):
        embedded.apply_embedded()
    choice = embedded.selection
    assert choice and choice.program and choice.program.model.name == "Measure"
    assert choice.channel.settings == SerialSettings(baudrate=9600)
    assert embedded.isVisible()
    embedded.dispose()
    embedded.deleteLater()


def test_inline_serial_suggestions_never_pick_a_port_or_apply_on_enter(
    ui_ctx: UiContext, qtbot: QtBot
) -> None:
    parent = QWidget()
    qtbot.addWidget(parent)
    parent.resize(920, 540)
    parent.show()
    entry = LibraryEntry("bench", "1", "", "bench", "custom")
    item = CatalogDevice(entry, "Demo", "", 0, (("wire", ChannelDraft(SerialSettings())),), ())
    info = DeviceInfo(ChannelKind.SERIAL, (DeviceKey("path", "COM8"),), "Adapter", "COM8")
    scan = ScanResult(ChannelKind.SERIAL, (info,))
    page = DeviceCatalog(ui_ctx, (item,), parent, last_scan=lambda _: scan, embedded=True)
    page.resize(parent.size())
    page.show()
    QApplication.processEvents()
    picker = page.findChild(QComboBox, "catalog_ports")
    assert picker is not None and picker.isVisible() and picker.count() == 1
    assert not picker.currentText() and picker.itemText(0) == "COM8"
    picker.setCurrentIndex(0)
    assert page.serial_port.text() == "COM8"
    accepted = QSignalSpy(page.accepted)
    rejected = QSignalSpy(page.rejected)
    for target in (page.serial_port, page.search, page, page.devices):
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape):
            QTest.keyClick(target, key)
    assert page.isVisible() and page.result() == 0
    assert accepted.count() == rejected.count() == 0
    page.reset_button.click()
    assert not page.serial_port.text()
    scan = ScanResult(ChannelKind.SERIAL, (info,), errors=("scan_failed",))
    page.reset_button.click()
    assert picker.count() == 0 and not picker.currentText()
    picker.setEditText("COM4")
    page.apply_embedded()
    assert accepted.count() == 1
    assert page.selection and page.selection.channel.settings == SerialSettings(port="COM4")
