"""Reset appearance on the selected plot without replacing measurement sources."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.domain.plot_settings import CurveSettings, PlotSettings
from protobench.presentation.areas.plots import PlotsArea

pytestmark = pytest.mark.qt


def test_reset_plot_appearance_preserves_measurements_and_undo(
    qtbot: QtBot, tmp_path: Path
) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = build(app, tmp_path / "plot.ini")
    area = PlotsArea(ctx)
    qtbot.addWidget(area)
    try:
        first = area.add_plot_widget()
        original = first.settings
        base = PlotSettings()
        line = CurveSettings(
            id="signal", field="value", source="meter", scale=2.0, offset=1.0, axis="right"
        )
        other = CurveSettings(id="baseline", field="ref", color_slot=1, visible=False)
        normal = replace(
            base,
            title_text="Sample",
            right_y=replace(base.right_y, title="Signal", unit="mV"),
            second_y_enabled=True,
            second_y_confirmed=True,
            role="meter",
            max_points=2000,
            max_gap_ms=12.5,
            curves=(line, other),
        )
        custom = replace(
            normal,
            grid=replace(normal.grid, major=replace(normal.grid.major, visible=False)),
            right_y=replace(normal.right_y, range_mode="fixed", max_value=80.0),
            curves=(replace(line, color_slot=5, width=3.5), replace(other, marker="o")),
            legend=replace(normal.legend, visible=False),
            auto_scroll=False,
        )
        active = area.add_plot_widget(custom)
        assert active.settings == custom
        assert active.series.ingest_values("signal", [(0.0, 3.0), (1.0, 5.0)]) == 2
        points = active.series.points("signal")
        area.settings_toggle.setChecked(True)
        panel = area.settings_panel
        for language in ("ru", "en"):
            ctx.translator.set_language(language)
            area.retranslate()
            assert panel.reset_defaults.text() == ctx.t("common.reset_defaults")
            assert panel.reset_defaults.toolTip() == ctx.t("plots.reset_defaults_tip")

        panel.reset_defaults.click()
        assert active.settings == normal and first.settings == original
        assert panel.major_grid.isChecked() and panel.legend_visible.isChecked()
        assert active.series.points("signal") == points
        panel.reset_defaults.click()
        assert area.undo_stack.count() == 1
        area.set_active_plot(first)
        area.undo_stack.undo()
        assert active.settings == custom and first.settings == original
        area.undo_stack.redo()
        assert active.settings == normal and first.settings == original
        assert active.series.points("signal") == points
    finally:
        area.shutdown()
