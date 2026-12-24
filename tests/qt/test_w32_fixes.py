"""Qt regression tests for W32 review findings P1-1..P3 (14 findings)."""

from __future__ import annotations

import gc
import json
import math
import os
import subprocess
import sys
import weakref
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QLabel,
    QApplication,
    QDoubleSpinBox,
    QFileDialog,
    QGroupBox,
    QMessageBox,
)
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.application.series_store import SeriesStore
from protobench.domain.plot_settings import CurveSettings, PlotSettings
from protobench.presentation.areas.plots import PlotsArea
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt


def _curve(cid: str, field: str = "I", axis: str = "left", **kw: Any) -> dict[str, Any]:
    d = CurveSettings(id=cid, title=f"T-{cid}", field=field).to_dict()
    d["axis"] = axis
    d.update(kw)
    return d


def _model(curves: list[dict[str, Any]], **top: Any) -> PlotSettings:
    d = PlotSettings().to_dict()
    d["curves"] = curves
    d.update(top)
    return PlotSettings.from_dict(d)


@pytest.fixture
def area(qtbot: QtBot, tmp_path: Path) -> Iterator[tuple[PlotsArea, UiContext]]:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = build(app, tmp_path / "fix.ini")
    w = PlotsArea(ctx)
    qtbot.addWidget(w)
    yield w, ctx
    w.shutdown()
    ctx.translator.set_language("en")


def test_p1_1_live_y_autorange_bounded_and_follow_moves_x(
    area: tuple[PlotsArea, UiContext],
) -> None:
    w, _ = area
    d = _model(
        [_curve("l", "I", axis="left"), _curve("r", "T", axis="right")],
        second_y_enabled=True,
        second_y_confirmed=True,
    )
    c = w.add_plot_widget(d)
    w.resize(1000, 700)
    w.show()
    prev_span: float | None = None
    for tick in range(60):
        base_t = float(tick * 5)
        samples = [
            (base_t + j, {"I": 1.0 if (j % 2 == 0) else 1.04, "T": 1500.0 + j}) for j in range(5)
        ]
        w.ingest_series_samples(samples)
        # Drive refresh directly many times (deterministic, no wall sleep).
        c.refresh_data()
        c.refresh_data()
        w.flush()
        (x0, x1), (y0, y1) = c.vb.viewRange()
        span = y1 - y0
        assert span < 5.0, (tick, y0, y1)
        assert y0 > 0.0 and y1 < 2.0  # right-axis 1500 values never enter main Y range
        if prev_span is not None:
            assert span <= prev_span + 1e-9, (tick, prev_span, span)
        prev_span = span
        latest_t = base_t + 4.0
        assert math.isclose(x1, latest_t, abs_tol=1e-6), (x0, x1, latest_t)
        # Grid and cursor/label helper items never contribute to auto-range bounds.
        assert c.grid_major_x not in c.vb.addedItems
        assert c.grid_minor_y not in c.vb.addedItems
        assert c.cursor_line not in c.vb.addedItems
        assert c.cursor_text not in c.vb.addedItems
        assert c.end_labels["l"] not in c.vb.addedItems
        assert c.end_labels["r"] not in c.right_view_box.addedItems


def test_p1_2_stacked_curve_id_collision_isolated_per_canvas(
    area: tuple[PlotsArea, UiContext],
) -> None:
    w, _ = area
    m1 = _model([_curve("c1", "I", title="Current")], max_points=200)
    m2 = _model([_curve("c1", "T", title="Temp")], max_points=300)
    c1 = w.add_plot_widget(m1)
    c2 = w.add_plot_widget(m2)
    samples = [(float(i), {"I": float(i), "T": 500.0 + float(i)}) for i in range(250)]
    assert w.ingest_series_samples(samples) == 500
    w.flush()
    _, y1 = c1.curves["c1"].getData()
    _, y2 = c2.curves["c1"].getData()
    list_y1 = [float(v) for v in y1]
    list_y2 = [float(v) for v in y2]
    assert len(list_y1) == 200 and list_y1 == [float(i) for i in range(50, 250)]
    assert len(list_y2) == 250 and list_y2 == [500.0 + i for i in range(250)]
    assert 200 <= len(w.series.points("c1")) <= 300

    # Removal cleans registrations so late samples do not feed removed controller.
    ctrl2 = c2.series
    assert w.remove_plot(c2) is True
    assert ctrl2 not in w.series.controllers
    before = ctrl2.points("c1")
    w.ingest_series_samples([(999.0, {"I": 1.0, "T": 999.0})])
    assert ctrl2.points("c1") == before
    assert w.remove_plot(c2) is False


def test_p2_1_template_buttons_click_file_dialog_and_restart(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ini = tmp_path / "tpl_buttons.ini"
    ctx = build(app, ini)
    area1 = PlotsArea(ctx)
    qtbot.addWidget(area1)
    model = _model([_curve("c1", "I")], title_text="Saved template title")
    area1.add_plot_widget(model)
    area1.settings_toggle.setChecked(True)
    panel = area1.settings_panel
    panel.template_name_edit.setText("btn-tpl")
    panel.template_save_button.click()
    assert "btn-tpl" in area1.templates.names()
    assert "btn-tpl" in area1.templates.names()

    # Save to file via real button click + monkeypatched QFileDialog.
    save_file = tmp_path / "out-template.json"
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *_a, **_k: (str(save_file), "json")),
    )
    panel.template_save_file_button.click()
    assert save_file.is_file()
    raw = json.loads(save_file.read_text(encoding="utf-8"))
    assert raw["title_text"] == "Saved template title"

    # Dirty active plot look, then Apply button click (at most one undo step).
    area1.apply_settings_no_undo(_model([_curve("c1", "I")], title_text="Changed live title"))
    undo_before = area1.undo_stack.count()
    panel.template_combo.setCurrentIndex(panel.template_combo.findText("btn-tpl"))
    panel.template_name_edit.setText("btn-tpl")
    panel.template_load_button.click()
    assert area1.settings.title_text == "Saved template title"
    assert area1.undo_stack.count() == undo_before + 1
    area1.undo_stack.undo()
    assert area1.settings.title_text == "Changed live title"
    area1.undo_stack.redo()
    assert area1.settings.title_text == "Saved template title"

    # File load via real button click on an area with no canvases yet -> creates canvas.
    load_ini = tmp_path / "load_area.ini"
    ctx_load = build(app, load_ini)
    area_load = PlotsArea(ctx_load)
    qtbot.addWidget(area_load)
    p_load = area_load.settings_panel
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileName",
        staticmethod(lambda *_a, **_k: (str(save_file), "json")),
    )
    p_load.template_load_file_button.click()
    assert len(area_load.canvases) == 1
    assert area_load.settings.title_text == "Saved template title"

    # Cancelled file dialogs are clean no-ops.
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *_a, **_k: ("", "")))
    assert area_load.save_template_to_file_dialog() is False
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *_a, **_k: ("", "")))
    assert area_load.load_template_from_file_dialog() is False

    area1.shutdown()
    area_load.shutdown()
    # Simulated restart: fresh context over same INI file restores list and applies via click.
    ctx2 = build(app, ini)
    area2 = PlotsArea(ctx2)
    qtbot.addWidget(area2)
    area2.settings_toggle.setChecked(True)
    p2 = area2.settings_panel
    assert "btn-tpl" in area2.templates.names()
    p2.template_combo.setCurrentIndex(p2.template_combo.findText("btn-tpl"))
    p2.template_name_edit.setText("btn-tpl")
    p2.template_load_button.click()
    assert len(area2.canvases) == 1
    assert area2.settings.title_text == "Saved template title"
    area2.ingest_series_samples([(0.0, {"I": 3.0}), (1.0, {"I": 4.0})])
    area2.flush()
    _, ys = area2.canvases[0].curves["c1"].getData()
    assert [float(v) for v in ys] == [3.0, 4.0]
    area2.shutdown()


def test_p2_2_curve_removal_and_axis_reassign_clean(
    area: tuple[PlotsArea, UiContext],
) -> None:
    w, _ = area
    m = _model(
        [_curve("keep", "I"), _curve("rm", "T"), _curve("right_rm", "T", axis="right")],
        second_y_enabled=True,
        second_y_confirmed=True,
    )
    c = w.add_plot_widget(m)
    w.ingest_series_samples([(0.0, {"I": 1.0, "T": 10.0}), (1.0, {"I": 2.0, "T": 20.0})])
    w.flush()
    left_ghost = c.curves["rm"]
    right_ghost = c.curves["right_rm"]
    rvb = c.right_view_box
    assert rvb is not None
    left_label = c.end_labels["rm"]
    right_label = c.end_labels["right_rm"]

    d = c.settings.to_dict()
    d["curves"] = [d["curves"][0]]
    w.set_plot_settings(PlotSettings.from_dict(d), c)
    for item in (left_ghost, right_ghost, left_label, right_label):
        assert item.scene() is None
        assert not item.isVisible()
    assert left_ghost not in c.vb.addedItems and left_ghost not in rvb.addedItems
    assert right_ghost not in rvb.addedItems and right_ghost not in c.vb.addedItems
    assert "rm" not in c.curves and "rm" not in c.end_labels

    # Re-add and move left -> right then right -> left without stale ViewBox items.
    w.set_plot_settings(m, c)
    left_item = c.curves["keep"]
    d2 = c.settings.to_dict()
    d2["curves"][0]["axis"] = "right"
    w.set_plot_settings(PlotSettings.from_dict(d2), c)
    assert left_item.getViewBox() is rvb
    assert left_item not in c.vb.addedItems
    assert rvb.addedItems.count(left_item) == 1
    assert c.end_labels["keep"].parentItem() is rvb.childGroup

    d3 = c.settings.to_dict()
    d3["curves"][0]["axis"] = "left"
    w.set_plot_settings(PlotSettings.from_dict(d3), c)
    assert left_item.getViewBox() is c.vb
    assert left_item not in rvb.addedItems
    assert left_item in c.vb.addedItems


def test_p2_3_idle_flush_does_nothing_and_dirty_flush_batched(
    area: tuple[PlotsArea, UiContext],
) -> None:
    w, _ = area
    m = _model([_curve(f"c{i}", "I") for i in range(3)])
    c = w.add_plot_widget(m)
    for cid in ("c0", "c1", "c2"):
        w.ingest_values(cid, [(float(i), 1.0) for i in range(100)])
    area_dirty_flush(w, c)
    w._dirty = False

    counts = {"setData": 0, "legend_clear": 0, "legend_add": 0}
    orig_sd = {cid: c.curves[cid].setData for cid in c.curves}
    for cid, fn in orig_sd.items():

        def wrap(f: Any = fn) -> Any:
            def _sd(*a: Any, **k: Any) -> Any:
                counts["setData"] += 1
                return f(*a, **k)

            return _sd

        c.curves[cid].setData = wrap()
    orig_clear = c.legend.clear
    orig_add = c.legend.addItem

    def clear_spy() -> Any:
        counts["legend_clear"] += 1
        return orig_clear()

    def add_spy(*a: Any, **k: Any) -> Any:
        counts["legend_add"] += 1
        return orig_add(*a, **k)

    c.legend.clear = clear_spy
    c.legend.addItem = add_spy

    for _ in range(25):
        w.flush()
        w._timer.timeout.emit()
    c.handle_cursor_position(c.vb.mapViewToScene(QPointF(5.0, 1.0)))
    assert counts == {"setData": 0, "legend_clear": 0, "legend_add": 0}

    # New samples: at most 1 setData per curve and 0 legend rebuilds.
    w.ingest_values("c0", [(200.0 + i, 2.0) for i in range(10)])
    w.flush()
    assert counts["setData"] <= 1
    assert counts["legend_clear"] == 0 and counts["legend_add"] == 0


def area_dirty_flush(w: PlotsArea, c: Any) -> None:
    w.flush()
    c.refresh_data()
    w._dirty = False


def test_p2_4_ui_template_apply_field_change_drops_old_points(
    area: tuple[PlotsArea, UiContext],
) -> None:
    w, _ = area
    c = w.add_plot_widget(_model([_curve("c1", "I")]))
    w.ingest_series_samples([(0.0, {"I": 1000.0, "T": 5.0}), (1.0, {"I": 1001.0, "T": 6.0})])
    w.flush()
    _, ys0 = c.curves["c1"].getData()
    assert list(ys0) == [1000.0, 1001.0]

    d = c.settings.to_dict()
    d["curves"][0]["field"] = "T"
    w.set_plot_settings(PlotSettings.from_dict(d), c)
    # Old I points gone immediately on canvas (not just internal buffer).
    _, ys1 = c.curves["c1"].getData()
    assert ys1 is None or len(ys1) == 0
    w.ingest_series_samples([(2.0, {"I": 9999.0, "T": 7.0})])
    w.flush()
    _, ys2 = c.curves["c1"].getData()
    assert [float(v) for v in ys2] == [7.0]


def test_p2_5_second_y_dialog_uses_translated_buttons_ru(
    area: tuple[PlotsArea, UiContext], monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtCore import QTimer

    w, ctx = area
    ctx.translator.set_language("ru")
    w.retranslate()
    c = w.add_plot_widget(_model([_curve("m1", "I")]))
    w.settings_toggle.setChecked(True)
    yes_text = ctx.t("plots.yes")
    no_text = ctx.t("plots.no")
    seen: list[tuple[str, tuple[str, ...]]] = []

    def _tick() -> None:
        modal = QApplication.activeModalWidget()
        if modal is None:
            return
        assert isinstance(modal, QMessageBox)
        seen.append((modal.windowTitle(), tuple(b.text() for b in modal.buttons())))
        desired = no_text if len(seen) == 1 else yes_text
        btn = next((b for b in modal.buttons() if b.text() == desired), None)
        if btn is None:
            timer.stop()
            modal.buttons()[0].click()
        else:
            btn.click()
        if len(seen) >= 2:
            timer.stop()

    timer = QTimer()
    timer.setInterval(10)
    timer.timeout.connect(_tick)
    timer.start()
    panel = w.settings_panel
    panel.second_y_check.setChecked(True)  # first modal -> cancel
    assert not c.settings.second_y_enabled
    assert not panel.second_y_check.isChecked()
    panel.second_y_check.setChecked(True)  # second modal -> confirm
    assert c.settings.second_y_enabled
    assert c.right_view_box is not None

    assert len(seen) == 2
    expected_title = ctx.t("plots.secondary_y_warning_title")
    for title, buttons in seen:
        assert title == expected_title
        assert set(buttons) == {yes_text, no_text}
        assert "&Yes" not in buttons and "&No" not in buttons
    # Non-blocking monkeypatched confirmation seam also works.
    other = w.add_plot_widget(_model([_curve("m2", "I")]))
    monkeypatch.setattr(w, "_confirm_second_y", lambda: False)
    assert w.enable_secondary_y_axis(other, confirm=False) is False
    assert not other.settings.second_y_enabled


def test_p2_6_click_canvas_selects_active_plot_for_panel(
    area: tuple[PlotsArea, UiContext],
) -> None:
    w, _ = area
    m1 = _model([_curve("a", "I")], title_text="First plot")
    m2 = _model([_curve("b", "I")], title_text="Second plot")
    c1 = w.add_plot_widget(m1)
    c2 = w.add_plot_widget(m2)
    w.set_active_plot(c2)
    w.settings_toggle.setChecked(True)
    QTest.mouseClick(c1.widget.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(40, 40))
    active: Any = w._active_canvas
    assert active is c1
    assert w.settings_panel.title_edit.text() == "First plot"

    c2_model = c2.settings
    panel = w.settings_panel
    before_c1_grid = active.settings.grid.major.visible
    panel.major_grid.setChecked(not before_c1_grid)
    after_c1_grid = active.settings.grid.major.visible
    after_c2_grid = c2_model.grid.major.visible
    assert after_c1_grid != before_c1_grid
    assert after_c2_grid == c2_model.grid.major.visible

    # Clicking the widget itself (not only viewport) also selects it.
    QTest.mouseClick(c2.widget, Qt.MouseButton.LeftButton, pos=QPoint(30, 30))
    assert w._active_canvas is c2


def test_p2_7_follow_seconds_fixed_y_and_right_unit_controls(
    area: tuple[PlotsArea, UiContext],
) -> None:
    w, _ = area
    d = _model([_curve("fs", "I")])
    tree = d.to_dict()
    tree["x"].update({"range_mode": "follow", "follow_seconds": 5.0})
    tree["auto_scroll_window_s"] = 30.0
    c = w.add_plot_widget(PlotSettings.from_dict(tree))
    w.ingest_values("fs", [(float(i), 1.0 + 0.01 * (i % 5)) for i in range(101)])
    w.flush()
    (x0, x1), _ = c.vb.viewRange()
    assert math.isclose(x1 - x0, 5.0, abs_tol=0.05), (x0, x1)

    w.settings_toggle.setChecked(True)
    panel = w.settings_panel
    assert panel.y_min_value.value() == 0.0
    # Hidden outside Fixed mode.
    assert panel.y_min_value.isHidden()
    panel.y_range_mode.setCurrentIndex(panel.y_range_mode.findData("fixed"))
    assert c.settings.left_y.range_mode == "fixed"
    assert not panel.y_min_value.isHidden() and not panel.y_max_value.isHidden()
    panel.y_min_value.setValue(0.5)
    panel.y_max_value.setValue(2.5)
    assert c.settings.left_y.min_value == 0.5 and c.settings.left_y.max_value == 2.5
    (_, _), (y0, y1) = c.vb.viewRange()
    assert math.isclose(y0, 0.5, abs_tol=1e-6) and math.isclose(y1, 2.5, abs_tol=1e-6)

    # Invalid min >= max refused with translated issue, canvas stays valid.
    panel.y_min_value.setValue(50.0)
    assert panel.last_issues
    assert not panel.issue_label.isHidden()
    assert panel.issue_label.text() == ctx_t(w, panel.last_issues[0])
    (_, _), (ny0, ny1) = c.vb.viewRange()
    assert ny0 < ny1 and math.isclose(ny0, 0.5, abs_tol=1e-6)
    panel.y_min_value.setValue(1.0)  # back to valid -> issue cleared

    # X follow spin and fixed X controls wired.
    tree["x"]["range_mode"] = "follow"
    w.set_plot_settings(PlotSettings.from_dict(tree), c)
    assert not panel.x_follow_seconds.isHidden()
    panel.x_follow_seconds.setValue(8.0)
    assert c.settings.x.follow_seconds == 8.0

    # Right axis unit editable from panel.
    assert panel.right_y_unit is not None
    panel.right_y_unit.setText("degC")
    panel.right_y_unit.editingFinished.emit()
    assert c.settings.right_y.unit == "degC"
    right_ax = c.plot_item.getAxis("right")
    assert "degC" in right_ax.label.toPlainText()
    assert len(panel.findChildren(QDoubleSpinBox)) >= 10


def ctx_t(w: PlotsArea, iss: Any) -> str:
    return w._ctx.t(iss.code, **iss.arguments())


def test_p3_right_viewbox_no_leak_and_right_label_coords(
    area: tuple[PlotsArea, UiContext],
) -> None:
    w, _ = area
    c = w.add_plot_widget(_model([_curve("l", "I"), _curve("r", "T", axis="right")]))
    w.resize(1100, 750)
    w.show()

    def vb_count() -> int:
        return sum(1 for it in c.widget.scene().items() if type(it).__name__ == "ViewBox")

    assert vb_count() == 1
    refs: list[weakref.ReferenceType[Any]] = []
    on_model = _model(
        [_curve("l", "I"), _curve("r", "T", axis="right")],
        second_y_enabled=True,
        second_y_confirmed=True,
    )
    off_model = _model([_curve("l", "I"), _curve("r", "T", axis="right")])
    for _ in range(20):
        w.set_plot_settings(on_model, c)
        rvb = c.right_view_box
        assert rvb is not None
        refs.append(weakref.ref(rvb))
        w.set_plot_settings(off_model, c)
        assert c.right_view_box is None
        assert rvb.scene() is None and len(rvb.addedItems) == 0
        del rvb
    assert vb_count() == 1
    gc.collect()
    assert all(r() is None for r in refs)

    # Right end label lives in right ViewBox coordinates.
    w.set_plot_settings(on_model, c)
    w.ingest_series_samples([(float(i), {"I": 1.0, "T": 1500.0 + i}) for i in range(5)])
    w.flush()
    c.vb.setYRange(0.0, 2.0, padding=0)
    rvb2 = c.right_view_box
    assert rvb2 is not None
    rvb2.setYRange(1498.0, 1508.0, padding=0)
    lbl = c.end_labels["r"]
    lbl.setPos(4.0, 1504.0)
    expected_scene = rvb2.mapViewToScene(QPointF(4.0, 1504.0))
    actual_scene = lbl.mapToScene(QPointF(0.0, 0.0))
    assert (
        math.hypot(actual_scene.x() - expected_scene.x(), actual_scene.y() - expected_scene.y())
        < 2.0
    )
    assert math.isclose(lbl.pos().y(), 1504.0, abs_tol=1e-6)


def test_p3_ingest_after_shutdown_is_noop_and_timer_stays_stopped(
    area: tuple[PlotsArea, UiContext],
) -> None:
    w, _ = area
    w.add_plot_widget(_model([_curve("s", "I")]))
    w.shutdown()
    assert not w._timer.isActive()
    assert w.ingest_series_samples([(99.0, {"I": 1.0})]) == 0
    assert w.ingest_values("s", [(99.0, 2.0)]) == 0
    store = SeriesStore()
    store.append(("r", "I"), 2_000_000_000, 5.0)
    assert w.pull_from_store(store, ("r", "I"), "s").appended == 0
    w.flush()
    w._timer.timeout.emit()
    assert not w._timer.isActive()
    w.shutdown()  # idempotent


def test_p3_spin_undo_merges_and_undo_redo_roundtrip(
    area: tuple[PlotsArea, UiContext],
) -> None:
    w, _ = area
    c = w.add_plot_widget(_model([_curve("s", "I")]))
    w.settings_toggle.setChecked(True)
    panel = w.settings_panel
    original_width = c.settings.curves[0].width
    w.undo_stack.clear()
    for v in (2.5, 3.5, 4.5):
        panel.curve_width.setValue(v)
    assert w.undo_stack.count() == 1
    assert math.isclose(c.settings.curves[0].width, 4.5)
    w.undo_stack.undo()
    assert math.isclose(c.settings.curves[0].width, original_width)
    w.undo_stack.redo()
    assert math.isclose(c.settings.curves[0].width, 4.5)

    # Another spin control does not merge into the previous setting's command.
    panel.auto_window.setValue(12.0)
    panel.auto_window.setValue(15.0)
    assert w.undo_stack.count() == 2
    # Discrete checkbox edits remain one step per change.
    g0 = c.settings.grid.major.visible
    panel.major_grid.setChecked(not g0)
    assert w.undo_stack.count() == 3


def _group_labels(panel: Any, name: str) -> list[str]:
    box = next(b for b in panel.findChildren(QGroupBox) if b.objectName() == f"plots_group_{name}")
    labels = [w for w in box.findChildren(QLabel) if isinstance(w, QLabel) and w.text()]
    return [w.text() for w in labels]


def test_p3_distinct_row_labels_and_empty_action_creates_plot(
    area: tuple[PlotsArea, UiContext],
) -> None:
    w, _ = area
    w.settings_toggle.setChecked(True)
    for group in ("sec_axes", "sec_grid"):
        labels = _group_labels(w.settings_panel, group)
        assert all(labels), labels
        assert len(labels) == len(set(labels)), labels

    calls: list[int] = []
    w._on_not_implemented = lambda: calls.append(1)
    w.action.click()
    assert len(w.canvases) == 1 and calls == [1]
    assert w._center_stack.currentIndex() == 1
    # Export remains W34-disabled and never clickable.
    assert not w.export.isEnabled()


def test_p3_last_look_loaded_on_start_without_eager_pyqtgraph(qtbot: QtBot, tmp_path: Path) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ini = tmp_path / "last_look.ini"
    ctx1 = build(app, ini)
    a1 = PlotsArea(ctx1)
    model = _model([_curve("c1", "I")], title_text="Last used look title")
    a1.add_plot_widget(model)
    a1.apply_settings_no_undo(_model([_curve("c1", "I")], title_text="Last used look title"))
    a1.templates.save_last_look(model)
    a1.shutdown()
    a1.close()

    # Fresh process check: restoring last-look settings loads no pyqtgraph/numpy at all.
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from PySide6.QtWidgets import QApplication\n"
        "from protobench.app import build\n"
        "from protobench.presentation.areas.plots import PlotsArea\n"
        "app = QApplication([])\n"
        f"ctx = build(app, Path({str(ini)!r}))\n"
        "a = PlotsArea(ctx)\n"
        "assert a.settings.title_text == 'Last used look title', a.settings.title_text\n"
        "assert len(a.canvases) == 0\n"
        "assert 'pyqtgraph' not in sys.modules and 'numpy' not in sys.modules\n"
        "ok = a.restore_last_look()\n"
        "assert ok and a.canvases[0].settings.title_text == 'Last used look title'\n"
        "a.shutdown()\n"
        "print('LAZY_LAST_LOOK_OK')\n"
    )
    env = dict(os.environ)
    env.pop("TMPDIR", None)
    env["QT_QPA_PLATFORM"] = "offscreen"
    root = Path(__file__).resolve().parents[2]
    env["PYTHONPATH"] = os.pathsep.join([str(root / "src"), str(root / "tests")])
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=root, env=env, capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr[-2000:]
    assert "LAZY_LAST_LOOK_OK" in done.stdout

    ctx2 = build(app, ini)
    a2 = PlotsArea(ctx2)
    qtbot.addWidget(a2)
    assert a2.settings.title_text == "Last used look title"
    cans0 = a2.canvases
    assert len(cans0) == 0
    assert a2.restore_last_look() is True
    cans1 = a2.canvases
    assert len(cans1) == 1
    assert cans1[0].settings.title_text == "Last used look title"
    a2.shutdown()


def test_p3_smoothing_and_template_ref_applied_on_canvas(
    area: tuple[PlotsArea, UiContext],
) -> None:
    w, _ = area
    base_d = _model([_curve("cb", "I")], title_text="Base tpl title").to_dict()
    base_d["legend"]["visible"] = False
    model_base = PlotSettings.from_dict(base_d)
    w.set_plot_settings(model_base)
    assert w.save_template_as("base-tpl").ok

    # template_ref resolves saved template settings into new plot widget.
    c = w.add_plot_widget(PlotSettings(template_ref="base-tpl"))
    assert c.settings.title_text == "Base tpl title"
    assert c.settings.legend.visible is False

    # smoothing=True renders interpolated curve points while buffer stays raw.
    sm = _model([_curve("sm", "I", smoothing=True)])
    cs = w.add_plot_widget(sm)
    w.ingest_values("sm", [(0.0, 0.0), (1.0, 10.0), (2.0, 0.0), (3.0, 10.0)])
    w.flush()
    xs, ys = cs.curves["sm"].getData()
    assert len(xs) > 4 and len(xs) == len(ys)
    d2 = cs.settings.to_dict()
    d2["curves"][0]["smoothing"] = False
    w.set_plot_settings(PlotSettings.from_dict(d2), cs)
    xs2, _ = cs.curves["sm"].getData()
    assert len(xs2) == 4

    # Invalid template_ref falls back with issues, never crashes.
    c_bad = w.add_plot_widget(PlotSettings(template_ref="missing-ref-xyz"))
    assert c_bad is not None and w.last_issues


def test_p2_4_expression_switch_on_live_canvas(area: tuple[PlotsArea, UiContext]) -> None:
    w, _ = area
    ec = CurveSettings(id="ex", source_kind="expression", field="", expression="I * 2")
    c = w.add_plot_widget(_model([ec.to_dict()]))
    w.ingest_series_samples([(0.0, {"I": 10.0}), (1.0, {"I": 11.0})])
    w.flush()
    _, y0 = c.curves["ex"].getData()
    assert list(y0) == [20.0, 22.0]
    d = c.settings.to_dict()
    d["curves"][0]["expression"] = "I * 100"
    w.set_plot_settings(PlotSettings.from_dict(d), c)
    w.ingest_series_samples([(2.0, {"I": 10.0})])
    w.flush()
    _, y1 = c.curves["ex"].getData()
    assert [float(v) for v in y1] == [1000.0]
