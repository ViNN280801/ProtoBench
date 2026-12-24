"""W33 plot UI tests: widget clicks, role chooser, X-Y, markers, live and retranslate."""

from __future__ import annotations

import pytest
from typing import Any, cast
from PySide6.QtCore import QSize, Qt
from pytestqt.qtbot import QtBot

from protobench.domain.plot_settings import CurveSettings, DerivedSeriesSpec, PlotSettings
from protobench.presentation.areas.plots import PlotsArea
from protobench.presentation.context import UiContext
from qt.layout_probe import clipped_widgets

pytestmark = pytest.mark.qt


def _model(**overrides: object) -> PlotSettings:
    base: dict[str, Any] = {
        "title_text": "Alignment plot",
        "auto_scroll": False,
        "curves": (CurveSettings(id="c0", field="I", title="Initial"),),
    }
    base.update(overrides)
    return PlotSettings(**base)


def test_panel_real_clicks_alignment_and_role_xy_chooser(qtbot: QtBot, ui_ctx: UiContext) -> None:
    area = PlotsArea(ui_ctx)
    qtbot.addWidget(area)
    try:
        canvas = area.add_plot_widget(_model())
        area.settings_toggle.setChecked(True)
        area.set_role_choices(
            (("th", "Thermostat"), ("ph", "Photometer")),
            {"th": (("T", "Temperature"),), "ph": (("A", "Absorbance"), ("I", "Intensity"))},
        )
        panel = area.settings_panel
        panel.ensure_built()
        undo_before = area.undo_stack.count()

        idx_ph = panel.role_combo.findData("ph")
        assert idx_ph >= 0
        panel.role_combo.setCurrentIndex(idx_ph)
        assert area.settings.role == "ph"
        assert panel.y_series_combo.findData("A") >= 0

        panel.alignment_method.setCurrentIndex(panel.alignment_method.findData("linear"))
        panel.max_gap_ms.setValue(250.0)
        assert area.settings.alignment_method == "linear"
        assert area.settings.max_gap_ms == pytest.approx(250.0)
        assert area.undo_stack.count() > undo_before

        area.undo_stack.undo()
        assert area.settings.max_gap_ms is None

        panel.alignment_method.setCurrentIndex(panel.alignment_method.findData("linear"))
        panel.max_gap_ms.setValue(2000.0)
        panel.x_mode_combo.setCurrentIndex(panel.x_mode_combo.findData("series"))
        assert panel.x_series_combo.findData("I") >= 0
        panel.x_series_combo.setCurrentIndex(panel.x_series_combo.findData("I"))
        panel.y_series_combo.setCurrentIndex(panel.y_series_combo.findData("A"))
        cast("Any", qtbot).mouseClick(panel.apply_binding_button, Qt.MouseButton.LeftButton)

        assert area.settings.x_mode == "series"
        assert area.settings.x_series == "I"
        bound = [
            c for c in canvas.settings.curves if c.field == "A" and c.role_title == "Photometer"
        ]
        assert len(bound) == 1
        assert bound[0].title == "Absorbance"
        curve_id = bound[0].id

        canvas.set_series_data(
            {
                "I": [(0.0, 20.0), (1000.0, 30.0)],
                "A": [(0.0, 0.1), (500.0, 0.2), (1000.0, 0.3)],
            }
        )
        item = canvas.curves[curve_id]
        xs, ys = item.getData()
        assert [float(v) for v in xs] == pytest.approx([20.0, 25.0, 30.0])
        assert [float(v) for v in ys] == pytest.approx([0.1, 0.2, 0.3])
        labels = [lab.text for _it, lab in canvas.legend.items]
        assert "Photometer: Absorbance" in labels

        # Derived series selectable through Y combo and committed on button click.
        d = area.settings.to_dict()
        d["derived_series"] = [
            DerivedSeriesSpec(
                id="od", expression="-log10(A / 1.0)", title="OD", unit="AU", base="A"
            ).to_dict()
        ]
        area.apply_settings_no_undo(PlotSettings.from_dict(d))
        panel.set_role_choices(
            (("th", "Thermostat"), ("ph", "Photometer")),
            {"th": (("T", "Temperature"),), "ph": (("A", "Absorbance"),)},
        )
        panel.role_combo.setCurrentIndex(panel.role_combo.findData("ph"))
        d_idx = panel.y_series_combo.findData("derived:od")
        assert d_idx >= 0
        panel.y_series_combo.setCurrentIndex(d_idx)
        cast("Any", qtbot).mouseClick(panel.apply_binding_button, Qt.MouseButton.LeftButton)
        assert any(c.field == "od" for c in area.settings.curves)
        derived_curve = next(c for c in area.settings.curves if c.field == "od")
        od_x, od_y = canvas.curves[derived_curve.id].getData()
        assert len(list(od_x)) == 3 and len(list(od_y)) == 3, (
            list(od_x),
            list(od_y),
            area.settings.x_series,
            area.settings.x_mode,
        )

        # Runtime retranslate switches labels and accessible names on open widgets.
        en_text = panel.apply_binding_button.text()
        ui_ctx.translator.set_language("ru")
        area.retranslate()
        assert panel.apply_binding_button.text() == ui_ctx.t("plots.apply_binding")
        assert panel.apply_binding_button.text() != en_text
        assert panel.alignment_method.accessibleName() == ui_ctx.t("plots.lbl_alignment_method")
        ui_ctx.translator.set_language("en")
        area.retranslate()
        assert panel.apply_binding_button.text() == en_text

        area.show()
        for size in (QSize(640, 480), QSize(1280, 800)):
            area.resize(size)
            qtbot.wait(5)
            assert clipped_widgets(area) == []
    finally:
        area.shutdown()
        ui_ctx.translator.set_language("en")
    assert not area._timer.isActive()


def test_skew_markers_ignore_bounds_dropped_badge_and_cleanup(
    qtbot: QtBot, ui_ctx: UiContext
) -> None:
    area = PlotsArea(ui_ctx)
    qtbot.addWidget(area)
    canvas = area.add_plot_widget(
        _model(
            x_mode="series",
            x_series="T",
            alignment_method="rows",
            max_row_skew_ms=10.0,
            show_skew_markers=True,
            show_dropped_count=True,
            curves=(CurveSettings(id="ca", field="A", title="A", role_title="PH"),),
        )
    )
    try:
        t_samples = [(0.0, 20.0), (1000.0, 21.0), (2000.0, 22.0)]
        a_samples = [(0.0, 0.1), (1100.0, 0.2), (2000.0, 0.3), (3000.0, 0.4)]
        # row ids for rows method:
        from protobench.domain.alignment import Sample

        t_s = [Sample(t, v, i + 1) for i, (t, v) in enumerate(t_samples)]
        a_s = [Sample(t, v, i + 1) for i, (t, v) in enumerate(a_samples)]
        canvas.set_series_data({"T": t_s, "A": a_s})
        assert canvas.dropped_count == 1  # base row 4 has no X row 4
        assert not canvas.dropped_label.isHidden()
        assert ui_ctx.t("plots.dropped_count", count=1) in canvas.dropped_label.text()

        # Shift one T timestamp so row 2 skew exceeds 10 ms (values unchanged).
        t_skewed = [
            Sample(t_s[i].t + (500.0 if i == 1 else 0.0), t_s[i].value, i + 1) for i in range(3)
        ]
        canvas.set_series_data({"T": t_skewed, "A": a_s[:3]})
        assert canvas.dropped_count == 0
        assert canvas.skew_marker_count == 1
        assert canvas.skew_markers not in canvas.vb.addedItems  # added with ignoreBounds=True
        y0, y1 = canvas.vb.viewRange()[1]
        assert y0 < 0.1 and y1 > 0.3
        assert y1 - y0 < 1.0

        # Settings change disables skew markers and removes marker points cleanly.
        d = canvas.settings.to_dict()
        d["show_skew_markers"] = False
        area.set_plot_settings(PlotSettings.from_dict(d), canvas)
        assert canvas.skew_marker_count == 0
        assert not canvas.skew_markers.isVisible()

        # Clean refresh performs zero setData calls on curve and marker items.
        item = canvas.curves["ca"]
        curve_calls: list[object] = []
        marker_calls: list[object] = []
        orig_c = item.setData
        orig_m = canvas.skew_markers.setData

        def count_c(*a: object, **k: object) -> None:
            curve_calls.append(a)
            orig_c(*a, **k)

        def count_m(*a: object, **k: object) -> None:
            marker_calls.append(a)
            orig_m(*a, **k)

        item.setData = count_c
        canvas.skew_markers.setData = count_m
        canvas.refresh_data()
        canvas.refresh_data()
        assert curve_calls == []
        assert marker_calls == []
        item.setData = orig_c
        canvas.skew_markers.setData = orig_m
    finally:
        area.remove_plot(canvas)
        area.remove_plot(canvas)
        area.shutdown()
    assert not area._timer.isActive()


def test_live_canvas_incremental_linear_never_moves_earlier_points(
    qtbot: QtBot, ui_ctx: UiContext
) -> None:
    area = PlotsArea(ui_ctx)
    qtbot.addWidget(area)
    canvas = area.add_plot_widget(
        _model(
            x_mode="series",
            x_series="T",
            alignment_method="linear",
            max_gap_ms=50.0,
            auto_scroll=False,
            curves=(CurveSettings(id="y", field="A", title="A"),),
        )
    )
    try:
        canvas.append_aligned_samples(
            x={"T": [(0.0, 0.0), (10.0, 10.0)]}, y={"A": [(0.0, 0.0), (5.0, 1.0), (10.0, 2.0)]}
        )
        item = canvas.curves["y"]
        xs0, ys0 = item.getData()
        assert [float(v) for v in xs0] == [0.0, 5.0]
        assert [float(v) for v in ys0] == [0.0, 1.0]

        canvas.append_aligned_samples(x={"T": [(20.0, 20.0)]}, y={"A": [(25.0, 2.5)]})
        xs1, ys1 = item.getData()
        assert [float(v) for v in xs1][:2] == [float(v) for v in xs0]
        assert [float(v) for v in ys1][:2] == [float(v) for v in ys0]
        canvas.append_aligned_samples(x={"T": [(30.0, 30.0)]}, finalize=True)
        xs2, _ys2 = item.getData()
        assert [float(v) for v in xs2] == [0.0, 5.0, 10.0, 25.0]
    finally:
        area.shutdown()


def test_load_from_store_reads_full_per_run_buffers(qtbot: QtBot, ui_ctx: UiContext) -> None:
    from protobench.application.series_store import SeriesStore

    store = SeriesStore(max_points_per_series=5000, chunk_size=32)
    for i in range(1500):
        store.append(("run_a", "A"), i * 1_000_000, float(i))
        store.append(("run_b", "A"), i * 1_000_000 + 500_000, float(i * 2))
    area = PlotsArea(ui_ctx)
    qtbot.addWidget(area)
    try:
        model = _model(
            alignment_method="linear",
            max_gap_ms=1000.0,
            curves=(
                CurveSettings(id="a1", field="A", source="run_a", title="Run A"),
                CurveSettings(id="a2", field="A", source="run_b", title="Run B"),
            ),
        )
        canvas = area.add_aligned_plot(model, {})
        canvas.load_from_store(store, [("run_a", "A"), ("run_b", "A")], origin_ns=0)
        x1, y1 = canvas.curves["a1"].getData()
        x2, y2 = canvas.curves["a2"].getData()
        assert len(list(x1)) == 1500 and len(list(x2)) == 1500
        assert float(y1[-1]) == 1499.0 and float(y2[-1]) == 2998.0
    finally:
        area.shutdown()
