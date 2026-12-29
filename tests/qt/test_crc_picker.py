"""Choose catalogue CRCs through both protocol controls and keep existing layouts intact."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from checksum_reference import catalogue_lines
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QPushButton
from pytestqt.qtbot import QtBot

from protobench.application.protocol_editor import Row
from protobench.application.settings.app_keys import CRC_PICKER_SPLIT
from protobench.application.settings.facade import Settings
from protobench.domain.formats.aliases import ALIASES
from protobench.presentation.areas.protocol_editor import ProtocolArea
from protobench.presentation.context import UiContext
from protobench.presentation.protocol.crc_picker import CrcPicker
from protobench.presentation.protocol.properties import Framing
from qt.panel_gestures import drag, reset
from support import MemoryStore

pytestmark = pytest.mark.qt

# Greg Cook's RevEng catalogue, including the check of ASCII 123456789 for CRC-82/DARC.
MODELS = catalogue_lines()
DARC = "CRC-82/DARC"
DARC_CHECK = "0x09EA83F625023801FD612"
SUMS = ["SUM8", "SUM16", "XOR", "LRC", "RFC1071", "FLETCHER-16", "ADLER-32"]


@pytest.fixture
def picker(qtbot: QtBot, ui_ctx: UiContext) -> CrcPicker:
    dialog = CrcPicker(ui_ctx, "CRC-16/MODBUS")
    qtbot.addWidget(dialog)
    dialog.show()
    return dialog


def test_reveng_models_and_full_width_check_values(picker: CrcPicker) -> None:
    assert picker.models.count() == len(MODELS) == 113
    assert picker.current_name() == "CRC-16/MODBUS"
    assert "113" in picker.count_label.text()
    for index, model in enumerate(MODELS):
        picker.models.setCurrentRow(index)
        assert picker.current_name() == model.name
        assert picker.model_name.text() == model.name
        digits = (model.width + 3) // 4
        for field in ("poly", "init", "xorout", "check", "residue"):
            expected = getattr(model, field)
            assert picker.values[field].text() == f"0x{expected:0{digits}X}"
    assert picker.values["check"].text() == DARC_CHECK


def test_find_by_alias_or_name_and_filter_by_width(picker: CrcPicker, ui_ctx: UiContext) -> None:
    for alias, name in ALIASES.items():
        picker.search.setText(alias.lower())
        assert picker.current_name() == name
        assert alias in picker.aliases.text()

    picker.search.setText("ccitt false")
    assert picker.current_name() == "CRC-16/IBM-3740"
    picker.search.setText("crc82 darc")
    assert picker.current_name() == DARC
    picker.bits.setCurrentIndex(picker.bits.findData(16))
    assert picker.current_name() is None and not picker.choose.isEnabled()
    QTest.keyClick(picker.search, Qt.Key.Key_Return)
    assert picker.isVisible()
    picker.search.clear()
    assert picker.models.count() == sum(m.width == 16 for m in MODELS)
    picker.reset.click()
    assert picker.models.count() == 113
    assert not picker.reset.isEnabled()

    picker.search.setText("darc")
    picker.bits.setCurrentIndex(picker.bits.findData(82))
    assert picker.models.count() == 1
    assert picker.values["poly"].text() == "0x0308C0111011401440411"
    assert picker.values["check"].text() == DARC_CHECK
    ui_ctx.translator.set_language("ru")
    assert picker.current_name() == DARC
    assert picker.choose.text() == ui_ctx.t("crc_picker.choose")
    assert picker.values["refin"].text() == ui_ctx.t("crc_picker.yes")
    assert picker.values["refout"].text() == ui_ctx.t("crc_picker.yes")
    assert not ui_ctx.translator.missing


def test_keyboard_and_double_click(picker: CrcPicker) -> None:
    picker.search.setText("darc")
    picker.models.setCurrentRow(0)
    QTest.keyClick(picker.search, Qt.Key.Key_Down)
    assert picker.models.currentRow() == 1
    QTest.keyClick(picker.search, Qt.Key.Key_Up)
    assert picker.models.currentRow() == 0
    QTest.keyClick(picker.search, Qt.Key.Key_Tab)
    assert picker.bits.hasFocus()
    item = picker.models.item(1)
    point = picker.models.visualItemRect(item).center()
    QTest.mouseClick(picker.models.viewport(), Qt.MouseButton.LeftButton, pos=point)
    QTest.mouseDClick(picker.models.viewport(), Qt.MouseButton.LeftButton, pos=point)
    assert picker.result() == QDialog.DialogCode.Accepted
    assert picker.current_name() == item.text()


def test_splitter_restores_and_resets_without_changing_the_crc(
    picker: CrcPicker, qtbot: QtBot, ui_ctx: UiContext
) -> None:
    line = picker.fontMetrics().lineSpacing()
    picker.resize(50 * line, 28 * line)
    QApplication.processEvents()
    split = picker.panels
    assert split.orientation() == Qt.Orientation.Horizontal
    original = split.sizes()
    drag(split.handle(1), QPoint(5 * line, 0))
    chosen = split.sizes()
    assert chosen[0] > original[0]
    assert ui_ctx.settings.get(CRC_PICKER_SPLIT) == round(100 * chosen[0] / sum(chosen))
    picker.reject()

    other = CrcPicker(ui_ctx, DARC)
    qtbot.addWidget(other)
    other.resize(picker.size())
    other.show()
    QApplication.processEvents()
    assert abs(other.panels.sizes()[0] - chosen[0]) <= sum(chosen) // 100
    other.search.setText("darc")
    other.resize(30 * line, 30 * line)
    QApplication.processEvents()
    assert other.panels.orientation() == Qt.Orientation.Vertical
    assert min(other.panels.sizes()) > 0
    other.resize(picker.size())
    QApplication.processEvents()
    assert abs(other.panels.sizes()[0] - chosen[0]) <= sum(chosen) // 100
    reset(other.panels)
    assert not ui_ctx.settings.has(CRC_PICKER_SPLIT)
    assert other.panels.sizes() == original
    assert other.current_name() == DARC
    assert other.search.text() == "darc"


@pytest.mark.parametrize("bad", ("old", "19", "81"))
def test_splitter_rejects_invalid_ratios(qtbot: QtBot, ui_ctx: UiContext, bad: str) -> None:
    key = CRC_PICKER_SPLIT
    settings = Settings(MemoryStore({key.name: bad}), ui_ctx.settings.registry)
    assert settings.registry.get(key.name) is key
    assert not settings.has(key) and settings.get(key) == key.default
    dialog = CrcPicker(replace(ui_ctx, settings=settings), DARC)
    qtbot.addWidget(dialog)
    dialog.resize(50 * dialog.fontMetrics().lineSpacing(), dialog.height())
    dialog.show()
    QApplication.processEvents()
    sizes = dialog.panels.sizes()
    assert round(100 * sizes[0] / sum(sizes)) == key.default


def _choose_from(button: QPushButton, interact: Callable[[CrcPicker], None]) -> None:
    def during_dialog() -> None:
        dialog = QApplication.activeModalWidget()
        try:
            assert isinstance(dialog, CrcPicker)
            interact(dialog)
        finally:
            if isinstance(dialog, QDialog) and dialog.isVisible():
                dialog.reject()

    QTimer.singleShot(0, during_dialog)
    button.click()


def _names(combo: QComboBox) -> list[str]:
    return [combo.itemText(i) for i in range(combo.count())]


def test_simple_frame_preserves_sums_and_custom_layout(qtbot: QtBot, ui_ctx: UiContext) -> None:
    area = ProtocolArea(ui_ctx)
    qtbot.addWidget(area)
    area.show()
    button = area.details.fields["framing"]
    assert isinstance(button, QPushButton) and "CRC" in button.text()

    def set_model(dialog: CrcPicker) -> None:
        QTest.keyClicks(dialog.search, "crc-82")
        QTest.keyClick(dialog.search, Qt.Key.Key_Return)

    def edit_frame() -> None:
        dialog = QApplication.activeModalWidget()
        try:
            assert isinstance(dialog, Framing)
            combo = dialog.algorithm
            assert _names(combo) == [ui_ctx.t("editor.none"), *SUMS, *(m.name for m in MODELS)]
            combo.setCurrentText("RFC1071")
            _choose_from(dialog.crc_button, lambda picker: picker.reject())
            assert combo.currentText() == "RFC1071"
            _choose_from(dialog.crc_button, set_model)
            assert combo.currentText() == DARC
            dialog.ok.click()
        finally:
            if isinstance(dialog, QDialog) and dialog.isVisible():
                dialog.reject()

    QTimer.singleShot(0, edit_frame)
    button.click()
    blocks = area.draft.record(Row())["defaults"]["layout"]["blocks"]
    assert blocks[-1]["algorithm"] == DARC
    custom = Framing(area, ui_ctx, [*blocks, {"kind": "const", "id": "tail", "bytes": "FF"}])
    assert not custom.ok.isEnabled()
    assert not custom.crc_button.isEnabled()


def test_command_override_and_file_round_trip(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path
) -> None:
    area = ProtocolArea(ui_ctx)
    qtbot.addWidget(area)
    area.resize(1100, 700)
    area.show()
    area.add_command.click()
    command = area.row
    assert not area.details.fields["framing"].isVisible()
    area.change(command, "code", "31 32 33 34 35 36 37 38 39")
    blocks = area.draft.record(Row())["defaults"]["layout"]["blocks"]
    checksum = {
        "id": "crc",
        "kind": "checksum",
        "algorithm": "CRC-16/IBM-3740",
        "byte_order": "big",
        "range": {"from": "code", "to": "data"},
    }
    area.change(Row(), "defaults.layout.blocks", [*blocks, checksum])
    area.select(command)
    qtbot.waitUntil(lambda: area.save.isEnabled() and area.checked is not None)
    area.blocks.canvas.select_block("crc")
    panel = area.blocks.props_panel
    assert panel.scope_combo.currentData() == "command"
    assert _names(panel.algorithm_combo) == [*SUMS, *(m.name for m in MODELS)]
    assert panel.crc_button.isVisible() and panel.crc_button.isEnabled()

    def cancel(dialog: CrcPicker) -> None:
        assert dialog.current_name() == "CRC-16/IBM-3740"
        dialog.search.setText("modbus")
        QTest.keyClick(dialog.search, Qt.Key.Key_Escape)

    before = area.draft
    _choose_from(panel.crc_button, cancel)
    assert area.draft is before
    assert panel.algorithm_combo.currentText() == checksum["algorithm"]

    def apply(dialog: CrcPicker) -> None:
        dialog.bits.setCurrentIndex(dialog.bits.findData(82))
        dialog.choose.click()

    _choose_from(panel.crc_button, apply)
    assert area.draft.record(Row())["defaults"]["layout"]["blocks"][-1] == checksum
    assert area.draft.record(command)["overrides"]["layout"][-1]["props"]["algorithm"] == DARC
    expected = b"123456789" + int(DARC_CHECK, 16).to_bytes(11, "big")
    qtbot.waitUntil(lambda: area.checked is not None and area.checked.frame.wire == expected)
    assert panel.algorithm_combo.currentText() == DARC
    files = ui_ctx.protocol_files()
    for suffix in ("json", "yaml", "ini"):
        target = tmp_path / f"frame.{suffix}"
        files.save(area.draft, target, None)
        restored = files.read(target).draft
        assert files.check(restored, command.key, None).frame.wire == expected
    area.history.stack.undo()
    assert area.draft.record(command) == before.record(command)
