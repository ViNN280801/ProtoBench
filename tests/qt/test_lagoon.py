"""Theme defaults and the Observation search selector."""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QSpinBox,
    QStyle,
    QStyleOptionComboBox,
    QStyleOptionSpinBox,
)
from pytestqt.qtbot import QtBot

from protobench.application.settings import app_keys
from protobench.application.themes import THEME_ORDER
from protobench.presentation.context import UiContext
from protobench.presentation.observation import ObservationWindow

pytestmark = pytest.mark.qt


def test_default_and_explicit_theme_choices(ui_ctx: UiContext) -> None:
    assert app_keys.THEME.default == "lagoon"
    assert ui_ctx.themes.choice == "light"
    for choice in THEME_ORDER:
        ui_ctx.settings.set(app_keys.THEME, choice)
        assert ui_ctx.settings.get(app_keys.THEME) == choice
    ui_ctx.themes.apply("lagoon")
    assert ui_ctx.themes.theme.id == "lagoon"
    assert ui_ctx.t(ui_ctx.themes.theme.name_key) == "Lagoon"
    ui_ctx.translator.set_language("ru")
    assert ui_ctx.t(ui_ctx.themes.theme.name_key) not in {"Lagoon", "theme.lagoon"}


@pytest.mark.parametrize("language", ["ru", "en"])
def test_observation_search_modes_fit_and_change_with_keyboard(
    qtbot: QtBot, ui_ctx: UiContext, language: str
) -> None:
    ui_ctx.themes.apply("lagoon")
    window = ObservationWindow(ui_ctx, list, "")
    qtbot.addWidget(window)
    window.show()
    ui_ctx.translator.set_language(language)
    window.retranslate()
    window.resize(960, 600)
    QApplication.processEvents()
    modes = window.filters.mode
    assert window.width() == 960
    assert modes.count() == 3
    labels = ("terminal.mode.text", "terminal.mode.hex", "observation.filter.fields")
    for index, key in enumerate(labels):
        assert modes.tabText(index) == ui_ctx.t(key)
        rect = modes.tabRect(index)
        assert modes.rect().contains(rect)
        assert rect.width() >= modes.fontMetrics().horizontalAdvance(modes.tabText(index))
    modes.setFocus()
    for name in ("hex", "fields"):
        QTest.keyClick(modes, Qt.Key.Key_Right)
        assert window.filters.filters().mode == name
    assert window.filters.query.placeholderText() == ui_ctx.t("observation.filter.find_fields")
    window.filters.reset()
    assert window.filters.filters().mode == "text"


@pytest.mark.parametrize("spin_type", [QSpinBox, QDoubleSpinBox])
def test_stepper_buttons_and_editor_survive_theme_switch(
    qtbot: QtBot, ui_ctx: UiContext, spin_type: type[QSpinBox] | type[QDoubleSpinBox]
) -> None:
    spin = spin_type()
    qtbot.addWidget(spin)
    spin.setRange(0, 1000)
    spin.setSuffix(" ms")
    spin.setValue(123)
    spin.show()
    for choice in ("lagoon", "dark", "lagoon"):
        ui_ctx.themes.apply(choice)
        spin.adjustSize()
        QApplication.processEvents()
        option = QStyleOptionSpinBox()
        spin.initStyleOption(option)
        control = QStyle.ComplexControl.CC_SpinBox
        sub = QStyle.SubControl
        button = spin.style().subControlRect
        left = button(control, option, sub.SC_SpinBoxDown, spin)
        right = button(control, option, sub.SC_SpinBoxUp, spin)
        edit = button(control, option, sub.SC_SpinBoxEditField, spin)
        assert not left.intersects(edit) and not right.intersects(edit)
        if choice == "lagoon":
            assert left.right() < edit.left() < edit.right() < right.left()
            assert edit.width() >= spin.fontMetrics().horizontalAdvance(spin.text())
        QTest.mouseClick(spin, Qt.MouseButton.LeftButton, pos=left.center())
        assert spin.value() == 122
        QTest.mouseClick(spin, Qt.MouseButton.LeftButton, pos=right.center())
        assert spin.value() == 123


@pytest.mark.parametrize("editable", [False, True])
def test_combo_popup_works_and_leaves_room_for_arrow(
    qtbot: QtBot, ui_ctx: UiContext, editable: bool
) -> None:
    ui_ctx.themes.apply("lagoon")
    combo = QComboBox()
    qtbot.addWidget(combo)
    combo.setEditable(editable)
    combo.addItem(ui_ctx.t("monitor.direction"))
    combo.show()
    combo.adjustSize()
    QApplication.processEvents()
    option = QStyleOptionComboBox()
    combo.initStyleOption(option)
    control = QStyle.ComplexControl.CC_ComboBox
    sub = QStyle.SubControl
    edit = combo.style().subControlRect(control, option, sub.SC_ComboBoxEditField, combo)
    arrow = combo.style().subControlRect(control, option, sub.SC_ComboBoxArrow, combo)
    assert not edit.intersects(arrow)
    assert edit.width() >= combo.fontMetrics().horizontalAdvance(combo.currentText())
    QTest.mouseClick(combo, Qt.MouseButton.LeftButton, pos=arrow.center())
    assert combo.view().isVisible()
    combo.hidePopup()


def test_recording_defaults_preserve_filters(qtbot: QtBot, ui_ctx: UiContext) -> None:
    window = ObservationWindow(ui_ctx, list, "")
    qtbot.addWidget(window)
    window.show()
    window.size_limit.setValue(512)
    window.segments.setValue(42)
    window.filters.mode.setCurrentIndex(1)
    window.reset_limits.click()
    assert (window.size_limit.value(), window.segments.value()) == (64, 10)
    assert window.filters.mode.currentIndex() == 1
