"""Regression tests for A3 plain-text prompt banner and escaped tooltips."""

from __future__ import annotations

import html

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QComboBox, QLabel

from protobench.presentation.connection.connection_panel import (
    SECOND_LINE_ROLE,
    DeviceComboModel,
)
from protobench.presentation.context import UiContext
from security.a3_widgets import (
    TOKEN,
    dark_pixels,
    markup_font_payload,
    red_pixels,
    tooltip_red_pixels,
)
from security.make_a3_program_markup import (
    close_area,
    make_program_area,
    prompt_step_tooltip,
    start_to_prompt,
)


def _assert_visible_text(tip: str, expected: str) -> None:
    label = QLabel()
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByKeyboard)
    label.setText(tip)
    label.setSelection(0, len(expected))
    assert label.selectedText().replace("\u2029", "\n") == expected


def test_prompt_banner_plain_text_literal_and_plain_message(
    qapp: QApplication, ui_ctx: UiContext
) -> None:
    area = make_program_area(ui_ctx)
    area.resize(800, 600)
    area.show()
    try:
        assert area.prompt_text.textFormat() == Qt.TextFormat.PlainText
        assert area.prompt_meta.textFormat() == Qt.TextFormat.PlainText
        assert area._prompt_title.textFormat() == Qt.TextFormat.PlainText

        start_to_prompt(qapp, area)
        assert area.prompt.isVisible()
        assert area.prompt_text.text() == markup_font_payload()
        assert red_pixels(area.prompt_text) == 0
        assert dark_pixels(area.prompt_text) > 0

        area.prompt_text.setText("Plain prompt message 42")
        assert area.prompt_text.text() == "Plain prompt message 42"
        assert area.prompt_text.textFormat() == Qt.TextFormat.PlainText
        assert red_pixels(area.prompt_text) == 0
        assert dark_pixels(area.prompt_text) > 0
    finally:
        close_area(qapp, area)


def test_step_tooltip_escaped_nonempty_issue_escaped_display_plain(
    qapp: QApplication, ui_ctx: UiContext
) -> None:
    area = make_program_area(ui_ctx)
    area.resize(800, 600)
    area.show()
    try:
        model = area.steps_model
        model.set_step_issues({"p_msg": "<b>issue</b>"})
        tip = prompt_step_tooltip(area)
        assert tip and TOKEN in html.unescape(tip)
        assert "&lt;font" in tip and "<font" not in tip
        assert "&lt;b&gt;issue&lt;/b&gt;" in tip
        assert f"<font color='#ff0000'>{TOKEN}</font>" in html.unescape(tip)
        results = tooltip_red_pixels(tip, area.steps)
        assert results is not None and results and all(r == 0 for r in results)

        raw_display = model.data(model.index_of_step("p_msg", 2), int(Qt.ItemDataRole.DisplayRole))
        assert isinstance(raw_display, str)
        assert f"<font color='#ff0000'>{TOKEN}</font>" in raw_display
        assert "&lt;" not in raw_display
        _assert_visible_text(tip, f"{raw_display}\n<b>issue</b>")
    finally:
        close_area(qapp, area)


@pytest.mark.parametrize(
    "second",
    [
        "no own name - SN <font color='#ff0000'>QZLEG7</font>",
        f"S/N A&B {TOKEN}",
        f"It's > 2 {TOKEN}",
        f"line 1\nline 2 < 3  &  4 {TOKEN}",
        f"plain serial number {TOKEN}",
    ],
)
def test_combo_second_line_raw_tooltip_escaped_literal(qapp: QApplication, second: str) -> None:
    combo = QComboBox()
    main = "Main <b>title</b>"
    try:
        model = DeviceComboModel(combo)
        model.set_rows((("id-1", main, second, True, True),))
        idx = model.index(0, 0)
        tip = model.data(idx, int(Qt.ItemDataRole.ToolTipRole))
        assert isinstance(tip, str)
        assert model.data(idx, SECOND_LINE_ROLE) == second
        assert model.data(idx, int(Qt.ItemDataRole.DisplayRole)) == main
        results = tooltip_red_pixels(tip, combo)
        assert results is not None and results and all(r == 0 for r in results)
        _assert_visible_text(tip, second)
    finally:
        combo.deleteLater()
        QApplication.processEvents()
