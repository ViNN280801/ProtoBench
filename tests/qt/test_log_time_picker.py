"""Choose log time zones through the Exchange dock without changing the recorded data."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QDateTime, QTimeZone, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.exchange import Exchange
from protobench.application.settings import monitor
from protobench.domain.transport import Rx
from protobench.presentation.areas.exchange_dock import ExchangeDock
from protobench.presentation.areas.log_time_picker import LogTimePicker
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt


@pytest.fixture
def dock(qtbot: QtBot, ui_ctx: UiContext) -> ExchangeDock:
    widget = ExchangeDock(ui_ctx)
    qtbot.addWidget(widget)
    widget.resize(960, 400)
    widget.show()
    return widget


def test_zone_action_preserves_clock_on_cancel(dock: ExchangeDock, ui_ctx: UiContext) -> None:
    dock.clock.setCurrentIndex(2)
    assert dock.clock.currentData() == "delta"
    assert dock.clock.count() > 3
    dock.clock.showPopup()
    QTest.keyClick(dock.clock.view(), Qt.Key.Key_End)
    QTest.keyClick(dock.clock.view(), Qt.Key.Key_Return)
    QApplication.processEvents()
    dialog = QApplication.activeModalWidget()
    assert dialog and dialog.isVisible()
    assert dock.clock.currentData() == "delta"
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    assert ui_ctx.settings.get(monitor.CLOCK) == "delta"
    assert not ui_ctx.settings.has(monitor.TIME_ZONE)


def test_zone_updates_existing_rows_clipboard_and_latest_line(
    dock: ExchangeDock, ui_ctx: UiContext
) -> None:
    log = Exchange("local")
    log.post(Rx(1, b"123"))
    dock.bind({"local": log}, {"local": "A"}, "local")
    dock.view.selectRow(0)
    row = dock.table.rows[0]
    utc = row.stamp("absolute")

    ui_ctx.settings.apply_texts({monitor.TIME_ZONE.name: "Asia/Kathmandu"})
    shown = str(dock.table.index(0, 0).data())
    assert shown != utc and shown[8:] == utc[8:]
    assert dock.last.toolTip().startswith(shown)
    assert dock.view.currentIndex().row() == 0
    dock.copy.click()
    assert QApplication.clipboard().text().startswith(shown + "\t")
    assert row.stamp("absolute") == utc and log.since(0).records[0] == row
    assert "Asia/Kathmandu" in dock.clock.toolTip()
    ui_ctx.settings.apply_texts({monitor.TIME_ZONE.name: "Bogus/Zone"})
    assert dock.table.index(0, 0).data() == utc
    assert dock.last.toolTip().startswith(utc)
    assert dock.clock.currentText() == ui_ctx.t("monitor.clock.absolute")


def test_qt_catalogue_search_empty_selection_and_live_language(
    dock: ExchangeDock, ui_ctx: UiContext, qtbot: QtBot
) -> None:
    dialog = _open(dock)
    ids: list[str] = []
    for row in range(dialog.zones.rowCount()):
        item = dialog.zones.item(row, 0)
        assert item is not None
        ids.append(str(item.data(Qt.ItemDataRole.UserRole)))
    assert ids[:2] == ["UTC", "system"]
    assert set(ids) == {
        "system",
        *(bytes(key.data()).decode() for key in QTimeZone.availableTimeZoneIds()),
    }
    assert dialog.current_zone() == "UTC"
    qtbot.waitUntil(dialog.search.hasFocus)
    assert dialog.zones.accessibleName() and dialog.search.accessibleName()
    dialog.search.setText("NEW york")
    assert dialog.current_zone() == "America/New_York"
    ui_ctx.translator.set_language("ru")
    assert dialog.current_zone() == "America/New_York"
    assert dialog.choose.text() == ui_ctx.t("log_zone.choose")
    country = dialog.zones.item(dialog.zones.currentRow(), 1)
    assert country and country.text() == ui_ctx.t("country.us")
    for key, zone in (
        ("berlin", "Europe/Berlin"),
        ("london", "Europe/London"),
        ("new_york", "America/New_York"),
        ("moscow", "Europe/Moscow"),
        ("yekaterinburg", "Asia/Yekaterinburg"),
        ("novosibirsk", "Asia/Novosibirsk"),
    ):
        dialog.search.setText(ui_ctx.t(f"log_city.{key}"))
        assert dialog.current_zone() == zone
    dialog.search.setText(ui_ctx.t("log_city.moscow"))
    assert dialog.zones.isRowHidden(ids.index("Europe/Minsk"))
    dialog.search.setText(ui_ctx.t("country.ru"))
    assert not dialog.zones.isRowHidden(ids.index("Europe/Moscow"))
    dialog.search.setText("+05:30")
    assert not dialog.zones.isRowHidden(ids.index("Asia/Kolkata"))
    dialog.search.setText(ui_ctx.t("country.np"))
    assert dialog.current_zone() == "Asia/Kathmandu"
    dialog.search.setText("+05:45")
    assert not dialog.zones.isRowHidden(ids.index("Asia/Kathmandu"))
    dialog.search.setText("absent/*[")
    assert dialog.current_zone() is None and dialog.empty.isVisible()
    assert not dialog.choose.isEnabled()
    QTest.keyClick(dialog.search, Qt.Key.Key_Return)
    assert dialog.isVisible()
    dialog.reset.click()
    assert dialog.current_zone() == "UTC"
    QTest.keyClick(dialog.search, Qt.Key.Key_Down)
    assert dialog.current_zone() == "system"
    QTest.keyClick(dialog.search, Qt.Key.Key_Up)
    assert dialog.current_zone() == "UTC"
    dialog.cancel.click()
    assert not ui_ctx.translator.missing


def test_city_search_outranks_partial_group_names_and_preserves_aliases(
    dock: ExchangeDock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation.areas import log_time_picker

    names = ("Europe/Minsk", "Europe/Moscow", "Europe/London", "Asia/Kathmandu", "Asia/Katmandu")

    def display_name(zone: QTimeZone, instant: object, *_: object) -> str:
        if isinstance(instant, QDateTime):
            return ""
        if bytes(zone.id().data()) == b"Europe/Minsk":
            return "Moscow region"
        return "London region"

    monkeypatch.setattr(log_time_picker, "available_time_zones", lambda: names)
    monkeypatch.setattr(QTimeZone, "displayName", display_name)
    dialog = _open(dock)
    for name in names:
        dialog.search.setText(name.split("/")[-1])
        assert dialog.current_zone() == name
        visible = [
            row for row in range(dialog.zones.rowCount()) if not dialog.zones.isRowHidden(row)
        ]
        assert visible == [2 + names.index(name)]
    dialog.search.setText("Moscow region")
    assert dialog.current_zone() == "Europe/Minsk"
    dialog.cancel.click()


def test_language_change_preserves_selection_during_localized_search(
    dock: ExchangeDock, ui_ctx: UiContext
) -> None:
    ui_ctx.translator.set_language("ru")
    dialog = _open(dock)
    dialog.search.setText(ui_ctx.t("log_city.moscow"))
    assert dialog.current_zone() == "Europe/Moscow"
    ui_ctx.translator.set_language("en")
    assert dialog.current_zone() == "Europe/Moscow"
    assert dialog.parentWidget() is dock.window()
    dialog.search.setText("?" * 2048)
    assert len(dialog.search.text()) <= 128
    ui_ctx.translator.set_language("ru")
    assert dialog.current_zone() is None
    assert not dialog.choose.isEnabled()
    dialog.cancel.click()
    assert dock.table.time_zone == "UTC"


def test_choose_from_relative_restart_system_and_reset(
    dock: ExchangeDock, ui_ctx: UiContext, qtbot: QtBot, settings_file: Path
) -> None:
    dock.clock.setCurrentIndex(1)
    width = dock.clock.width()
    dialog = _open(dock)
    dialog.search.setText("Europe/Moscow")
    QTest.keyClick(dialog.search, Qt.Key.Key_Return)
    assert ui_ctx.settings.get(monitor.TIME_ZONE) == "Europe/Moscow"
    assert ui_ctx.settings.get(monitor.CLOCK) == "absolute"
    assert "Europe/Moscow" in dock.clock.accessibleDescription()
    assert ui_ctx.settings.sync() is None
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    restored_ctx = build(app, settings_file)
    restored = ExchangeDock(restored_ctx)
    qtbot.addWidget(restored)
    restored.resize(dock.size())
    restored.show()
    assert restored.table.time_zone == "Europe/Moscow"
    assert restored.clock.currentText() == dock.clock.currentText()
    dialog = _open(restored)
    assert dialog.current_zone() == "Europe/Moscow"
    QTest.keyClick(dialog, Qt.Key.Key_Escape)

    dialog = _open(dock)
    dialog.zones.setCurrentCell(1, 0)
    item = dialog.zones.item(1, 0)
    assert item is not None
    point = dialog.zones.visualItemRect(item).center()
    QTest.mouseClick(dialog.zones.viewport(), Qt.MouseButton.LeftButton, pos=point)
    QTest.mouseDClick(dialog.zones.viewport(), Qt.MouseButton.LeftButton, pos=point)
    assert ui_ctx.settings.get(monitor.TIME_ZONE) == "system"
    assert dock.clock.width() == width
    ui_ctx.settings.set(monitor.SIZE, 5)
    dock._reset_view()
    assert dock.table.time_zone == "UTC" and not ui_ctx.settings.has(monitor.TIME_ZONE)
    assert ui_ctx.settings.get(monitor.SIZE) == 5


def _open(dock: ExchangeDock) -> LogTimePicker:
    dock.clock.showPopup()
    QTest.keyClick(dock.clock.view(), Qt.Key.Key_End)
    QTest.keyClick(dock.clock.view(), Qt.Key.Key_Return)
    QApplication.processEvents()
    dialog = QApplication.activeModalWidget()
    assert isinstance(dialog, LogTimePicker)
    return dialog
