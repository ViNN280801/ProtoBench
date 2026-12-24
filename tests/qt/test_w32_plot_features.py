"""UX65-UX69 features, multi-Y warning, cursor, pan/zoom/auto-scroll and undo."""

from __future__ import annotations

import math
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication, QGroupBox, QMessageBox
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.domain.plot_settings import PALETTE_DARK, PALETTE_LIGHT, PlotSettings
from protobench.presentation.areas.plots import PlotsArea
from protobench.presentation.context import UiContext
from protobench.presentation.plots.canvas import grid_segments
from qt.test_areas_smoke import assert_translated

pytestmark = pytest.mark.qt


def _curve(cid: str, slot: int = 0, axis: str = "left", marker: str = "o") -> dict[str, Any]:
    return {
        "id": cid,
        "title": f"Series {cid}",
        "role_title": "Role",
        "legend_text": "",
        "source_kind": "field",
        "field": "I",
        "expression": "",
        "scale": 1.0,
        "offset": 0.0,
        "axis": axis,
        "unit": "",
        "color": "",
        "color_slot": slot,
        "width": 2.0,
        "style": "solid",
        "marker": marker,
        "marker_size": 7.0,
        "visible": True,
        "smoothing": False,
        "end_label": True,
    }


def multi_model(*curves: dict[str, Any], second_y: bool = False) -> PlotSettings:
    t = PlotSettings().to_dict()
    t["title_text"] = "Look"
    t["second_y_enabled"] = second_y
    t["curves"] = list(curves) if curves else [_curve("one", 0)]
    return PlotSettings.from_dict(t)


@pytest.fixture
def area(qtbot: QtBot, tmp_path: Path) -> Iterator[tuple[PlotsArea, UiContext]]:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ctx = build(app, tmp_path / "features.ini")
    widget = PlotsArea(ctx)
    qtbot.addWidget(widget)
    yield widget, ctx
    widget.shutdown()
    ctx.translator.set_language("en")
    ctx.themes.apply("light")
    ctx.icons.set_theme(ctx.themes.theme)


def test_ux65_stacked_plots_shared_x_and_add_button(area: tuple[PlotsArea, UiContext]) -> None:
    w, _ = area
    calls: list[int] = []
    w._on_not_implemented = lambda: calls.append(1)
    w.add_plot.click()
    w.add_plot.click()
    w.add_plot.click()
    assert len(w.canvases) == 3 and not w.card.isVisible()
    assert calls == []
    c0, c1, _ = w.canvases
    c0.vb.setXRange(12.0, 64.0, padding=0)
    QApplication.processEvents()
    x1 = c1.vb.viewRange()[0]
    assert math.isclose(x1[0], 12.0, abs_tol=1e-6) and math.isclose(x1[1], 64.0, abs_tol=1e-6)
    assert c0.settings.curves[0].color_slot != c1.settings.curves[0].color_slot
    w.action.click()
    assert calls == [1]


def test_ux66_default_separate_and_explicit_second_y_with_warning(
    area: tuple[PlotsArea, UiContext], monkeypatch: pytest.MonkeyPatch
) -> None:
    w, _ = area
    model = multi_model(_curve("l", 0, "left"), _curve("r", 1, "right"))
    canvas = w.add_plot_widget(model)
    assert bool(canvas.settings.second_y_enabled) is False
    assert canvas.right_view_box is None

    warnings: list[str] = []

    def fake_warning(_parent: Any, title: Any, text: Any, *_a: Any) -> Any:
        warnings.append(str(title) + "|" + str(text))
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "warning", staticmethod(fake_warning))
    w.settings_panel.second_y_check.setChecked(True)
    assert len(warnings) == 1 and warnings[0].strip()
    assert bool(canvas.settings.second_y_enabled) is False
    assert not w.settings_panel.second_y_check.isChecked()

    monkeypatch.setattr(
        QMessageBox, "warning", staticmethod(lambda *_a, **_k: QMessageBox.StandardButton.Yes)
    )
    w.settings_panel.second_y_check.setChecked(True)
    assert bool(canvas.settings.second_y_enabled) is True
    w.undo_stack.undo()
    assert bool(canvas.settings.second_y_enabled) is False
    w.undo_stack.redo()
    assert bool(canvas.settings.second_y_enabled) is True

    w.set_plot_settings(model_with_right_enabled(), canvas)
    assert canvas.curve_view_box("l") is canvas.vb
    assert canvas.curve_view_box("r") is canvas.right_view_box
    assert canvas.plot_item.getAxis("right").isVisible()


def model_with_right_enabled() -> PlotSettings:
    return multi_model(_curve("l", 0, "left"), _curve("r", 1, "right"), second_y=True)


def test_ux66_curve_axis_change_to_right_requests_confirmation(
    area: tuple[PlotsArea, UiContext], monkeypatch: pytest.MonkeyPatch
) -> None:
    w, _ = area
    canvas = w.add_plot_widget(multi_model(_curve("a", 0, "left")))
    monkeypatch.setattr(
        QMessageBox, "warning", staticmethod(lambda *_a, **_k: QMessageBox.StandardButton.Yes)
    )
    panel = w.settings_panel
    panel.curve_axis.setCurrentIndex(panel.curve_axis.findData("right"))
    assert bool(canvas.settings.second_y_enabled) is True
    assert canvas.settings.curves[0].axis == "right"
    assert canvas.curve_view_box("a") is canvas.right_view_box


def test_ux68_palette_light_dark_stable_per_series_and_markers_end_labels(
    area: tuple[PlotsArea, UiContext],
) -> None:
    w, ctx = area
    model = multi_model(_curve("s0", 2, "left", "s"), _curve("s1", 5, "left", "t"))
    canvas = w.add_plot_widget(model)
    w.ingest_values("s0", [(0.0, 1.0), (1.0, 2.0)])
    w.ingest_values("s1", [(0.0, 3.0), (1.0, 4.0)])
    w.flush()
    c0 = canvas.curves["s0"]
    assert c0.opts["pen"].color().name().lower() == PALETTE_LIGHT[2].lower()
    assert c0.opts["symbol"] == "s" and c0.opts["symbolSize"] == 7.0
    assert canvas.end_labels["s0"].isVisible()
    assert canvas.end_labels["s0"].toPlainText() == "Role: Series s0"

    ctx.themes.apply("dark")
    w.apply_settings_no_undo(canvas.settings)
    assert canvas.curves["s0"].opts["pen"].color().name().lower() == PALETTE_DARK[2].lower()
    d = canvas.settings.to_dict()
    d["curves"] = list(reversed(d["curves"]))
    w.set_plot_settings(PlotSettings.from_dict(d), canvas)
    assert canvas.curves["s0"].opts["pen"].color().name().lower() == PALETTE_DARK[2].lower()

    panel = w.settings_panel
    panel.curve_combo.setCurrentIndex(panel.curve_combo.findData("s0"))
    panel.curve_end_label.setChecked(False)
    assert not canvas.end_labels["s0"].isVisible()


def test_grid_layers_and_spacing_and_pen_styles(area: tuple[PlotsArea, UiContext]) -> None:
    w, _ = area
    d = multi_model(_curve("g", 0)).to_dict()
    d["grid"]["minor"].update(
        {
            "visible": True,
            "spacing": "fixed",
            "spacing_value": 5.0,
            "color": "#123456",
            "width": 1.3,
        }
    )
    d["grid"]["major"].update({"visible": True, "color": "#654321", "width": 2.2, "style": "dash"})
    s = PlotSettings.from_dict(d)
    canvas = w.add_plot_widget(s)
    canvas.vb.setXRange(0.0, 100.0, padding=0)
    canvas.vb.setYRange(0.0, 50.0, padding=0)
    QApplication.processEvents()
    assert canvas.grid_major_x.isVisible() and canvas.grid_minor_y.isVisible()
    mx, my = canvas.grid_minor_y.getData()
    assert len(list(mx)) > 2 and len(list(my)) > 2
    assert canvas.grid_minor_y.opts["pen"].widthF() == 1.3
    assert canvas.grid_major_x.opts["pen"].widthF() == 2.2
    d2 = s.to_dict()
    d2["grid"]["minor"]["visible"] = False
    w.set_plot_settings(PlotSettings.from_dict(d2), canvas)
    assert not canvas.grid_minor_y.isVisible()
    assert grid_segments(0.0, 100.0, 0.0, 1.0, 0.0, vertical=False) == ([], [])
    assert grid_segments(float("nan"), 1.0, 0.0, 1.0, 1.0, vertical=True) == ([], [])
    xs, ys = grid_segments(0.0, 1e9, 0.0, 1.0, 0.01, vertical=True)
    assert len(xs) <= 400 and len(xs) == len(ys)


def test_pan_zoom_mouse_flags_and_auto_scroll_pause_resume(
    area: tuple[PlotsArea, UiContext],
) -> None:
    w, _ = area
    canvas = w.add_plot_widget(multi_model(_curve("s", 0)))
    w.ingest_values("s", [(float(i), float(i)) for i in range(5)])
    w.flush()
    assert canvas.vb.mouseEnabled() == [True, True]
    assert bool(canvas.settings.auto_scroll) is True and not bool(canvas.auto_scroll_paused)

    canvas.vb.sigRangeChangedManually.emit(1)
    assert bool(canvas.auto_scroll_paused) is True
    assert bool(w.follow_button.isEnabled()) is True
    x_before = canvas.vb.viewRange()[0]
    w.ingest_values("s", [(float(i), float(i)) for i in range(5, 50)])
    w.flush()
    x_during = canvas.vb.viewRange()[0]
    assert x_during == x_before

    w.follow_button.click()
    assert bool(canvas.auto_scroll_paused) is False
    x_after = canvas.vb.viewRange()[0]
    assert x_after[1] > x_during[1]
    assert not bool(w.follow_button.isEnabled())

    panel = w.settings_panel
    panel.pan_enabled.setChecked(False)
    assert canvas.vb.mouseEnabled() == [False, False]
    panel.zoom_enabled.setChecked(False)
    assert bool(canvas.settings.zoom_enabled) is False


def test_cursor_crosshair_and_readout_toggle_and_signal_wiring(
    area: tuple[PlotsArea, UiContext],
) -> None:
    w, _ = area
    canvas = w.add_plot_widget(multi_model(_curve("s", 0)))
    w.ingest_values("s", [(0.0, 10.0), (1.0, 20.0), (2.0, 30.0)])
    w.flush()
    assert not w.cursor_toggle.isChecked()
    w.cursor_toggle.click()
    assert bool(w.cursor_toggle.isChecked()) and canvas.settings.cursor_readout
    assert canvas.cursor_line.isVisible()

    scene_pt = canvas.vb.mapViewToScene(QPointF(1.2, 22.0))
    text = canvas.handle_cursor_position(scene_pt)
    assert "t = 1.2" in text and "y = " in text
    assert canvas.cursor_text.toPlainText() == text and canvas.cursor_text.isVisible()
    assert math.isclose(float(canvas.cursor_line.value()), 1.2, abs_tol=1e-6)
    assert "20.0" in text and "20,0" not in text

    canvas._on_proxy_position([scene_pt])
    w.cursor_toggle.click()
    assert not bool(w.cursor_toggle.isChecked()) and not canvas.cursor_line.isVisible()
    assert canvas.handle_cursor_position(scene_pt) == ""


def test_tick_formats_linear_log_and_axis_labels(area: tuple[PlotsArea, UiContext]) -> None:
    w, _ = area
    d = multi_model(_curve("t", 0)).to_dict()
    d["x"].update({"title": "Time", "unit": "s", "tick_format": "decimal", "scale": "log"})
    d["left_y"].update({"title": "V", "unit": "V", "tick_format": "scientific"})
    canvas = w.add_plot_widget(PlotSettings.from_dict(d))
    bottom = canvas.plot_item.getAxis("bottom")
    left = canvas.plot_item.getAxis("left")
    assert bottom.tickStrings([1.25, 2.5], 1.0, 1.0) == ["1.25", "2.5"]
    left_ticks = left.tickStrings([100.0], 1.0, 1.0)
    assert "e" in left_ticks[0]
    assert "Time" in bottom.label.toPlainText() and "s" in bottom.label.toPlainText()
    assert "V" in left.label.toPlainText()
    d["x"]["tick_format"] = "auto"
    w.set_plot_settings(PlotSettings.from_dict(d), canvas)
    assert isinstance(bottom.tickStrings([1.0, 2.0], 1.0, 1.0), list)


def test_retranslate_ru_en_ru_preserves_user_titles_and_names_and_no_undo_leak(
    area: tuple[PlotsArea, UiContext],
) -> None:
    w, ctx = area
    model = multi_model(_curve("c1", 1))
    model = PlotSettings.from_dict({**model.to_dict(), "title_text": "User Custom Title"})
    w.add_plot_widget(model)
    w.settings_toggle.setChecked(True)
    assert w.save_template_as("user-template").ok

    def chrome() -> tuple[str, str, str, str]:
        boxes = w.settings_panel.findChildren(QGroupBox)
        box = next(b for b in boxes if b.objectName() == "plots_group_sec_grid")
        return (
            w.add_plot.text(),
            w.settings_toggle.text(),
            box.title(),
            w.settings_panel.template_save_button.text(),
        )

    ctx.translator.set_language("ru")
    w.retranslate()
    ru = chrome()
    assert_translated(w, ctx)
    ctx.translator.set_language("en")
    w.retranslate()
    en = chrome()
    assert_translated(w, ctx)
    ctx.translator.set_language("ru")
    w.retranslate()
    ru2 = chrome()
    assert ru == ru2 and ru != en
    assert w.settings.title_text == "User Custom Title"
    assert "user-template" in w.templates.names()
    assert ctx.translator.missing == frozenset()
    w.shutdown()
    assert not w._timer.isActive()
    assert w.undo_stack.count() == 0
    assert shiboken6.isValid(w)


def test_settings_and_corrupt_ini_value_fallback(qtbot: QtBot, tmp_path: Path) -> None:
    from protobench.application.plot_templates import PlotTemplateStore
    from protobench.application.settings.app_keys import PLOT_TEMPLATE_SLOTS, build_registry
    from protobench.application.settings.facade import Settings
    from protobench.application.settings.memory_store import MemorySettingsStore

    raw = MemorySettingsStore()
    facade = Settings(raw, build_registry("en", []))
    store = PlotTemplateStore(facade)
    raw.write(PLOT_TEMPLATE_SLOTS[0].name, "not a dict json [")
    assert not store.load_last_look().ok
    raw.write("plots/default_look", '{"version": 99}')
    res = store.load_last_look()
    assert res.settings == PlotSettings() and res.issues


def test_plots_area_public_wrappers_and_no_plot_branches(
    area: tuple[PlotsArea, UiContext],
) -> None:
    w, _ = area
    assert list(w.plot_widgets) == []
    assert not w.enable_secondary_y_axis(confirm=True)
    w.pause_auto_scroll()
    assert not w.follow_button.isEnabled()
    w.cursor_toggle.setChecked(True)
    active0: Any = w._active_canvas
    assert active0 is None
    w.set_plot_settings(PlotSettings(title_text="Standalone"))
    assert w.settings.title_text == "Standalone"

    model = multi_model(_curve("p1", 0))
    c1 = w.add_plot_widget(model)
    c2 = w.add_plot_widget(PlotSettings())
    assert len(list(w.plot_widgets)) == 2
    w.set_active_plot(c2)
    active_c2: Any = w._active_canvas
    assert active_c2 is c2
    w.set_active_plot(c1)
    active_c1: Any = w._active_canvas
    assert active_c1 is c1
    w.set_active_plot(w)

    w._timer.stop()
    w.ingest_series_samples([(0.0, {"I": 2.0})])
    assert w._timer.isActive()
    w._timer.stop()
    w.ingest_values("series_1", [(1.0, 2.0)])
    w.ingest_values("p1", [(1.0, 3.0)])
    assert w._timer.isActive()

    from protobench.application.series_store import SeriesStore

    store = SeriesStore()
    store.append(("r", "I"), 2_000_000_000, 5.0)
    pr = w.pull_from_store(store, ("r", "I"), "p1")
    assert pr.appended == 1
    w.pause_auto_scroll()
    assert bool(c1.auto_scroll_paused)
    w.resume_auto_scroll()
    assert not bool(c1.auto_scroll_paused)

    assert w.enable_secondary_y_axis(c1, confirm=True)
    assert bool(c1.settings.second_y_enabled)
    w.settings_panel.second_y_check.setChecked(False)
    assert not bool(c1.settings.second_y_enabled)
    w._request_second_y(False)
    w.apply_settings_no_undo(model)

    w.close()
    assert w._shutdown_done and not w._timer.isActive()
