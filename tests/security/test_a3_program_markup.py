"""A3: program step messages from experiment files must render literally, not as HTML.

PS 14.9 / plan 7.1 and AD 10 (``Qt.PlainText`` for file/device texts; Qt AutoText renders
markup). Full-scale measured on base c865be5 (PySide6 6.9.3, offscreen):
- ATK-prog-prompt-1: valid program JSON with a prompt step message
  "<font color='#ff0000'>QZLEG7</font>" opened and run via ProgramsArea.start_run()
  displays the prompt banner with area.prompt_text.textFormat() == AutoText and paints
  104 saturated red pixels (420x80 render) from the <font color> tag.
- ATK-step-tooltip-1: the same prompt message (and log step message) appears in
  step_summary() -> StepTreeModel._tooltip (step_model.py:351) without escaping, returned
  for Qt.ToolTipRole on the steps tree. Showing that model tooltip string via
  QToolTip.showText renders an AutoText QLabel with 104 saturated red pixels.
Fix compatibility: both Qt.PlainText on the label and html.escape at the sink yield 0 red
pixels and keep TOKEN in the string.
"""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication

from security.a3_widgets import TOKEN, dark_pixels, red_pixels, tooltip_red_pixels
from security.make_a3_program_markup import (
    close_area,
    make_program_area,
    prompt_step_tooltip,
    start_to_prompt,
)
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.security


@pytest.mark.xfail(strict=True, reason="ATK-prog-prompt-1: prompt message HTML rendered in banner")
def test_program_prompt_message_renders_literal_not_html(
    qapp: QApplication, ui_ctx: UiContext
) -> None:
    area = make_program_area(ui_ctx)
    area.resize(800, 600)
    area.show()
    try:
        start_to_prompt(qapp, area)
        assert area.prompt.isVisible(), "expected operator prompt banner visible during prompt step"
        reds = red_pixels(area.prompt_text)
        darks = dark_pixels(area.prompt_text)
        assert TOKEN in area.prompt_text.text()
        assert reds == 0 and darks > 0, (
            f"program prompt message rendered as HTML markup in prompt banner: "
            f"textFormat={area.prompt_text.textFormat().name}, red_pixels={reds}, "
            f"dark_pixels={darks}, text={area.prompt_text.text()!r} (limit 0 red pixels)"
        )
    finally:
        close_area(qapp, area)


@pytest.mark.xfail(
    strict=True, reason="ATK-step-tooltip-1: program step tooltip renders HTML markup"
)
def test_program_step_tooltip_renders_literal_not_html(
    qapp: QApplication, ui_ctx: UiContext
) -> None:
    area = make_program_area(ui_ctx)
    area.resize(800, 600)
    area.show()
    try:
        tip = prompt_step_tooltip(area)
        results = tooltip_red_pixels(tip, area.steps) if tip else []
        assert not tip or (results is not None and all(r == 0 for r in results)), (
            f"program step tooltip rendered HTML markup from file message: "
            f"red pixel counts per visible tooltip label={results}, tooltip={tip!r} "
            f"(limit 0 red pixels)"
        )
    finally:
        close_area(qapp, area)
