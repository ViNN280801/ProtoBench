"""W33 review fix Qt regressions (R1, R2, R3, R5, R7, R8)."""

from __future__ import annotations

from typing import Any, cast

import pytest
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot

from protobench.application.plot_series import compute_plot_alignment
from protobench.domain.plot_settings import CurveSettings, DerivedSeriesSpec, PlotSettings
from protobench.presentation.areas.plots import PlotsArea
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt


def _live_model(**kw: Any) -> PlotSettings:
    base: dict[str, Any] = {
        "title_text": "Live",
        "auto_scroll": False,
        "x_mode": "series",
        "x_series": "T",
        "alignment_method": "linear",
        "max_gap_ms": 100.0,
        "curves": (CurveSettings(id="y", field="A", title="A"),),
    }
    base.update(kw)
    return PlotSettings(**base)


def test_r1_live_canvas_settings_apply_and_undo_redo_refresh_aligner(
    qtbot: QtBot, ui_ctx: UiContext
) -> None:
    area = PlotsArea(ui_ctx)
    qtbot.addWidget(area)
    try:
        canvas = area.add_plot_widget(_live_model())
        canvas.append_aligned_samples(
            x={"T": [(0.0, 10.0), (50.0, 20.0), (100.0, 30.0)]},
            y={"A": [(0.0, 0.0), (25.0, 1.0), (100.0, 3.0)]},
        )
        xs0, ys0 = canvas.curves["y"].getData()
        assert [float(v) for v in xs0] == pytest.approx([10.0, 15.0])
        assert [float(v) for v in ys0] == pytest.approx([0.0, 1.0])

        d = area.settings.to_dict()
        d["max_gap_ms"] = 1.0
        area.apply_settings_no_undo(PlotSettings.from_dict(d))
        xs1, ys1 = canvas.curves["y"].getData()
        # Bridge point at u=25 (span 50 ms > 1 ms) disappears immediately.
        assert 15.0 not in [float(v) for v in xs1]
        assert len(list(xs1)) == len(list(ys1)) < 3

        canvas.append_aligned_samples(
            x={"T": [(200.0, 40.0), (201.0, 41.0)]},
            y={"A": [(60.0, 1.5), (200.5, 2.5)]},
        )
        xs2, ys2 = canvas.curves["y"].getData()
        assert 15.0 not in [float(v) for v in xs2]
        assert 1.5 not in [float(v) for v in ys2]  # u=60 in span-50 bracket dropped
        assert 2.5 in [float(v) for v in ys2]  # small-gap point appears via new config

        # Undo/redo path through commit_settings refreshes aligner config and points.
        d_undo = area.settings.to_dict()
        assert d_undo["max_gap_ms"] == 1.0
        d_undo["max_gap_ms"] = 50.0
        area.set_plot_settings(PlotSettings.from_dict(d_undo), canvas)
        assert canvas._live_alignment is not None
        assert canvas._live_alignment._cfg.max_gap_ms == 50.0
        xs_50, _ys_50 = canvas.curves["y"].getData()
        assert 15.0 in [float(v) for v in xs_50]  # span 50 <= max_gap 50 restored
        area.undo_stack.undo()
        assert canvas._live_alignment._cfg.max_gap_ms == 1.0
        xs_u, _ys_u = canvas.curves["y"].getData()
        assert 15.0 not in [float(v) for v in xs_u]
        area.undo_stack.redo()
        assert canvas._live_alignment._cfg.max_gap_ms == 50.0
    finally:
        area.shutdown()


def test_r3_cross_role_xy_binding_via_real_clicks_and_time_reset(
    qtbot: QtBot, ui_ctx: UiContext
) -> None:
    area = PlotsArea(ui_ctx)
    qtbot.addWidget(area)
    try:
        canvas = area.add_plot_widget(_live_model(x_mode="time", x_series=""))
        area.settings_toggle.setChecked(True)
        area.set_role_choices(
            (("th", "Thermostat"), ("ph", "Photometer")),
            {
                "th": (("T", "Temperature"), ("Shared", "Shared TH")),
                "ph": (("A", "Absorbance"), ("Shared", "Shared PH")),
            },
        )
        p = area.settings_panel
        p.ensure_built()
        p.role_combo.setCurrentIndex(p.role_combo.findData("ph"))
        # X combo lists cross-role choices with role labels and plain sid itemData.
        x_idx_t = p.x_series_combo.findData("T")
        assert x_idx_t >= 0
        assert "th" in p.x_series_combo.itemText(x_idx_t)
        # Choose Y role ph, Y series A, X series T from role th; leave x_mode_combo at time.
        p.y_series_combo.setCurrentIndex(p.y_series_combo.findData("A"))
        p.x_series_combo.setCurrentIndex(x_idx_t)
        p.alignment_method.setCurrentIndex(p.alignment_method.findData("linear"))
        p.max_gap_ms.setValue(2000.0)
        cast("Any", qtbot).mouseClick(p.apply_binding_button, Qt.MouseButton.LeftButton)

        assert area.settings.x_mode == "series"
        assert area.settings.x_series == "T"
        assert area.settings.x_source == "th"
        bound = [
            c for c in canvas.settings.curves if c.field == "A" and c.role_title == "Photometer"
        ]
        assert bound, [c.field for c in canvas.settings.curves]
        cid = bound[-1].id

        data = {
            ("th", "T"): [(0.0, 20.0), (1000.0, 30.0)],
            ("ph", "T"): [(0.0, 99.0), (1000.0, 99.0)],
            ("ph", "A"): [(0.0, 0.1), (500.0, 0.2), (1000.0, 0.3)],
            "T": [(0.0, 20.0), (1000.0, 30.0)],
            "A": [(0.0, 0.1), (500.0, 0.2), (1000.0, 0.3)],
        }
        canvas.set_series_data(data)
        xs, ys = canvas.curves[cid].getData()
        assert [float(v) for v in xs] == pytest.approx([20.0, 25.0, 30.0])
        assert [float(v) for v in ys] == pytest.approx([0.1, 0.2, 0.3])

        # Same field name from two roles: X choice from ph picks role ph T buffer.
        p.role_combo.setCurrentIndex(p.role_combo.findData("ph"))
        # Select X "Shared" from th role entry (index 1 among Shared choices) vs default.
        shared_idxs = [
            i for i in range(p.x_series_combo.count()) if p.x_series_combo.itemData(i) == "Shared"
        ]
        assert len(shared_idxs) == 2
        # Choose specifically the ph Shared (role label starts with ph).
        idx_ph_shared = next(
            i for i in shared_idxs if p.x_series_combo.itemText(i).startswith("ph")
        )
        p.x_series_combo.setCurrentIndex(idx_ph_shared)
        cast("Any", qtbot).mouseClick(p.apply_binding_button, Qt.MouseButton.LeftButton)
        assert area.settings.x_series == "Shared"
        assert area.settings.x_source == "ph"

        # Selecting program run time resets x_mode to time.
        p.x_series_combo.setCurrentIndex(p.x_series_combo.findData(""))
        cast("Any", qtbot).mouseClick(p.apply_binding_button, Qt.MouseButton.LeftButton)
        assert area.settings.x_mode == "time"
        assert area.settings.x_series == ""
    finally:
        area.shutdown()


def test_r2_r8_derived_curve_live_and_right_axis_binding(qtbot: QtBot, ui_ctx: UiContext) -> None:
    area = PlotsArea(ui_ctx)
    qtbot.addWidget(area)
    try:
        spec = DerivedSeriesSpec(
            id="ratio",
            expression="A / B",
            title="Ratio",
            base="A",
            method="linear",
            max_gap_ms=1000.0,
            axis="right",
        )
        model = _live_model(
            x_series="X",
            second_y_enabled=True,
            derived_series=(spec,),
            curves=(CurveSettings(id="cr", field="ratio", title="Ratio", axis="right"),),
        )
        canvas = area.add_plot_widget(model)
        canvas.append_aligned_samples(
            x={"X": [(0.0, 1.0)]}, y={"A": [(0.0, 4.0)], "B": [(0.0, 2.0)]}
        )
        canvas.append_aligned_samples(
            x={"X": [(1000.0, 2.0), (2000.0, 3.0)]},
            y={"A": [(1000.0, 8.0)], "B": [(1000.0, 4.0)]},
        )
        canvas.append_aligned_samples(
            y={"A": [(2000.0, 12.0)], "B": [(2000.0, 3.0)]}, finalize=True
        )
        xs, ys = canvas.curves["cr"].getData()
        assert len(list(xs)) > 0 and len(list(ys)) == len(list(xs))
        assert [float(v) for v in ys] == pytest.approx([2.0, 2.0, 4.0])

        # Batch on same full inputs matches live after finalize.
        batch = compute_plot_alignment(
            model,
            {
                "X": [(0.0, 1.0), (1000.0, 2.0), (2000.0, 3.0)],
                "A": [(0.0, 4.0), (1000.0, 8.0), (2000.0, 12.0)],
                "B": [(0.0, 2.0), (1000.0, 4.0), (2000.0, 3.0)],
            },
        )
        assert [float(v) for v in xs] == pytest.approx(list(batch.curves["cr"].xs))
        assert [float(v) for v in ys] == pytest.approx(list(batch.curves["cr"].ys))

        # Panel binding of right-axis derived spec via real click sets axis right.
        model2 = _live_model(x_series="X", curves=(CurveSettings(id="c0", field="A"),))
        area.apply_settings_no_undo(model2)
        area.settings_panel.ensure_built()
        area.settings_panel._fill_source_combos()
        p = area.settings_panel
        # Refresh derived specs from model containing spec.
        area.apply_settings_no_undo(model)
        p.set_role_choices((("ph", "Photometer"),), {"ph": (("A", "Absorbance"),)})
        p.y_series_combo.setCurrentIndex(p.y_series_combo.findData("derived:ratio"))
        cast("Any", qtbot).mouseClick(p.apply_binding_button, Qt.MouseButton.LeftButton)
        rc = [c for c in area.settings.curves if c.field == "ratio"]
        assert rc and all(c.axis == "right" for c in rc)
        assert area.settings.second_y_enabled
        canvas.set_series_data(
            {
                "X": [(0.0, 1.0), (1000.0, 2.0), (2000.0, 3.0)],
                "A": [(0.0, 4.0), (1000.0, 8.0), (2000.0, 12.0)],
                "B": [(0.0, 2.0), (1000.0, 4.0), (2000.0, 3.0)],
            }
        )
        item = canvas.curves[rc[-1].id]
        gxs, gys = item.getData()
        assert len(list(gxs)) == 3 and len(list(gys)) == 3
        assert item.getViewBox() is canvas.right_view_box
    finally:
        area.shutdown()


def test_r2_unrelated_curve_does_not_drop_derived_on_canvas(
    qtbot: QtBot, ui_ctx: UiContext
) -> None:
    area = PlotsArea(ui_ctx)
    qtbot.addWidget(area)
    try:
        model = PlotSettings(
            x_mode="series",
            x_series="T",
            alignment_method="linear",
            max_gap_ms=1000.0,
            auto_scroll=False,
            derived_series=(
                DerivedSeriesSpec(
                    id="ratio",
                    expression="A / B",
                    base="A",
                    method="linear",
                    max_gap_ms=1000.0,
                ),
            ),
            curves=(CurveSettings(id="cr", field="ratio"),),
        )
        canvas = area.add_aligned_plot(
            model,
            {
                "T": [(0.0, 20.0), (100.0, 30.0), (200.0, 40.0)],
                "A": [(0.0, 10.0), (100.0, 20.0), (200.0, 30.0)],
                "B": [(0.0, 2.0), (100.0, 4.0), (200.0, 5.0)],
                "C": [(0.0, 7.0)],
            },
        )
        xs, ys = canvas.curves["cr"].getData()
        assert len(list(xs)) == 3 and len(list(ys)) == 3
        assert canvas.dropped_count == 0
    finally:
        area.shutdown()


def test_r7_panel_same_record_step_checkbox(qtbot: QtBot, ui_ctx: UiContext) -> None:
    area = PlotsArea(ui_ctx)
    qtbot.addWidget(area)
    try:
        area.add_plot_widget(_live_model())
        area.settings_toggle.setChecked(True)
        p = area.settings_panel
        p.ensure_built()
        cb = p.same_record_step_check
        cb.setChecked(True)
        assert area.settings.same_record_step is True
        cb.setChecked(False)
        assert area.settings.same_record_step is False
    finally:
        area.shutdown()


def test_r7_set_role_series_from_document_defaults_and_expr_binding(
    qtbot: QtBot, ui_ctx: UiContext
) -> None:
    from protobench.domain.model.experiment import (
        Alignment as DocAlignment,
        AlignmentMethod as DocMethod,
        ExperimentDocument,
        Role,
        Series,
        SeriesSource,
    )

    area = PlotsArea(ui_ctx)
    qtbot.addWidget(area)
    try:
        area.add_plot_widget(
            _live_model(x_mode="time", x_series="", alignment_method="auto", max_gap_ms=None)
        )
        area.settings_toggle.setChecked(True)
        doc = ExperimentDocument(
            id="d",
            name="Doc",
            roles=(Role(id="th", title="Thermostat"),),
            series=(
                Series(id="T", title="Temp", source=SeriesSource("th", "read_t", "T")),
                Series(id="twice", title="Double T", expression="T * 2"),
            ),
            alignment=DocAlignment(method=DocMethod.HOLD, max_gap_ms=250, max_row_skew_ms=15),
        )
        area.set_role_series_from_document(doc)
        assert area.settings.alignment_method == "hold"
        assert area.settings.max_gap_ms == pytest.approx(250.0)
        assert area.settings.max_row_skew_ms == pytest.approx(15.0)
        p = area.settings_panel
        p.ensure_built()
        p.role_combo.setCurrentIndex(p.role_combo.findData("th"))
        assert p.y_series_combo.findData("twice") >= 0
        p.y_series_combo.setCurrentIndex(p.y_series_combo.findData("twice"))
        p.x_series_combo.setCurrentIndex(p.x_series_combo.findData(""))
        cast("Any", qtbot).mouseClick(p.apply_binding_button, Qt.MouseButton.LeftButton)
        area.settings_panel.ensure_built()
        canvas = area._active_canvas
        assert canvas is not None
        canvas.set_series_data({"T": [(0.0, 5.0), (1000.0, 6.0)]})
        bound = [c for c in canvas.settings.curves if c.field == "twice"]
        assert bound
        xs, ys = canvas.curves[bound[-1].id].getData()
        assert [float(v) for v in ys] == pytest.approx([10.0, 12.0])
        assert len(list(xs)) == 2
    finally:
        area.shutdown()
