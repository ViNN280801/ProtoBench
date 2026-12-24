"""S6 first half: live plot updates, template save in settings + file, restart restore.

Image and CSV export belong to W34; export stays disabled with a translated tooltip.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest
import shiboken6
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from protobench.app import build
from protobench.domain.plot_settings import PlotSettings
from protobench.presentation.areas.plots import PlotsArea
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt


def s6_settings() -> PlotSettings:
    tree = PlotSettings().to_dict()
    tree["title_text"] = "A(t) live"
    tree["x"]["title"] = "t"
    tree["x"]["unit"] = "s"
    tree["left_y"]["title"] = "I"
    tree["left_y"]["unit"] = "mA"
    tree["max_points"] = 1000
    tree["curves"] = [
        {
            "id": "cur_i",
            "title": "I",
            "role_title": "Sensor",
            "legend_text": "",
            "source_kind": "field",
            "field": "I",
            "expression": "",
            "scale": 1.0,
            "offset": 0.0,
            "axis": "left",
            "unit": "mA",
            "color": "",
            "color_slot": 0,
            "width": 1.5,
            "style": "solid",
            "marker": "none",
            "marker_size": 6.0,
            "visible": True,
            "smoothing": False,
            "end_label": True,
        },
        {
            "id": "cur_a",
            "title": "A",
            "role_title": "Sensor",
            "legend_text": "",
            "source_kind": "expression",
            "field": "",
            "expression": "A = -log10(I / I0)",
            "scale": 1.0,
            "offset": 0.0,
            "axis": "left",
            "unit": "AU",
            "color": "",
            "color_slot": 3,
            "width": 2.0,
            "style": "solid",
            "marker": "o",
            "marker_size": 5.0,
            "visible": True,
            "smoothing": False,
            "end_label": True,
        },
    ]
    return PlotSettings.from_dict(tree)


def curve_arrays(item: Any) -> tuple[list[float], list[float]]:
    xs, ys = item.getData()
    return list(xs), list(ys)


def assert_curve_math(canvas: Any, count: int) -> None:
    xs_a, ys_a = curve_arrays(canvas.curves["cur_a"])
    xs_i, ys_i = curve_arrays(canvas.curves["cur_i"])
    assert len(xs_a) == count and len(xs_i) == count
    for idx in range(count):
        i_val = 0.1 * (idx + 1)
        i0_val = 1.0 + 0.05 * idx
        expected_a = -math.log10(i_val / i0_val)
        assert math.isclose(xs_a[idx], float(idx), abs_tol=1e-12)
        assert math.isclose(ys_a[idx], expected_a, rel_tol=0, abs_tol=1e-9), (
            idx,
            ys_a[idx],
            expected_a,
        )
        assert math.isclose(ys_i[idx], i_val, rel_tol=0, abs_tol=1e-9)


def assert_curve_math_indices(canvas: Any) -> None:
    _, ys_a = curve_arrays(canvas.curves["cur_a"])
    for idx in range(6):
        expected_a = -math.log10((0.1 * (idx + 1)) / (1.0 + 0.05 * idx))
        assert math.isclose(ys_a[idx], expected_a, rel_tol=0, abs_tol=1e-9)


def test_s6_live_update_template_save_restart_and_continue_feeding(
    qtbot: QtBot, tmp_path: Path
) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    ini = tmp_path / "protobench.ini"
    ctx1: UiContext = build(app, ini)
    template_dir = tmp_path / "my-templates"
    area1 = PlotsArea(ctx1, on_not_implemented=None)
    area1.template_dir = template_dir
    area1.resize(1100, 700)
    area1.show()
    try:
        assert area1.canvases == ()
        assert area1.export.isEnabled() is False
        assert area1.export.toolTip() == ctx1.t("plots.export_disabled_tip")
        # Settings toggle works without any plot canvas and without pyqtgraph widget creation.
        area1.settings_toggle.click()
        assert area1.settings_panel.isVisible()
        assert area1.canvases == ()
        area1.settings_toggle.click()

        canvas1 = area1.add_plot_widget(s6_settings())
        initial = [(float(i), {"I": 0.1 * (i + 1), "I0": 1.0 + 0.05 * i}) for i in range(6)]
        assert area1.ingest_series_samples(initial) == 12
        # Let the coalescing repaint timer drive pyqtgraph setData.
        qtbot.wait(120)
        QApplication.processEvents()
        assert_curve_math(canvas1, 6)

        # Domain edges (log10 x<=0) are dropped with counters, plot continues updating.
        dropped_before = area1.series.dropped_samples
        area1.ingest_series_samples([(6.0, {"I": 0.0, "I0": 1.0}), (7.0, {"I": -2.0, "I0": 1.0})])
        area1.flush()
        assert area1.series.dropped_samples == dropped_before + 2
        assert len(curve_arrays(canvas1.curves["cur_a"])[0]) == 6
        assert len(curve_arrays(canvas1.curves["cur_i"])[0]) == 8
        assert_curve_math_indices(canvas1)
        area1.ingest_series_samples([(8.0, {"I": 0.8, "I0": 1.0})])
        qtbot.wait(80)
        assert len(curve_arrays(canvas1.curves["cur_a"])[0]) == 7

        # Tune grid, fonts, legend, axis titles and curve marker via the live settings panel.
        panel = area1.settings_panel
        panel.minor_grid.setChecked(True)
        panel.title_edit.setText("Absorbance S6")
        panel.commit_now()
        panel.font_size_spins["title"].setValue(18.0)
        panel.font_bold_checks["title"].setChecked(True)
        panel.font_italic_checks["legend"].setChecked(True)
        panel.legend_pos.setCurrentIndex(panel.legend_pos.findData("outside_top"))
        panel.legend_frame.setChecked(False)
        panel.x_title.setText("Elapsed")
        panel.x_unit.setText("sec")
        panel.y_title.setText("Intensity")
        panel.commit_now()
        # Select expression curve and change its marker and palette colour slot.
        idx_a = panel.curve_combo.findData("cur_a")
        panel.curve_combo.setCurrentIndex(idx_a)
        panel.curve_marker.setCurrentIndex(panel.curve_marker.findData("d"))
        panel.curve_color_combo.setCurrentIndex(5)  # slot 4
        panel.legend_visible.setChecked(True)
        area1.flush()

        tuned = canvas1.settings
        assert tuned.grid.minor.visible is True
        assert tuned.title_text == "Absorbance S6"
        assert tuned.fonts.title.size == 18.0 and tuned.fonts.title.weight == "bold"
        assert tuned.fonts.legend.italic is True
        assert tuned.legend.position == "outside_top" and tuned.legend.frame is False
        assert tuned.x.title == "Elapsed" and tuned.x.unit == "sec"
        assert tuned.left_y.title == "Intensity"
        c_a = next(c for c in tuned.curves if c.id == "cur_a")
        assert c_a.marker == "d" and c_a.color_slot == 4
        assert canvas1.plot_item.titleLabel.font().pointSizeF() == 18.0
        assert canvas1.grid_minor_x.isVisible()

        # Undo / redo restore settings and canvas values (one entry per commit).
        undo_before = area1.undo_stack.count()
        panel.legend_visible.setChecked(False)
        assert area1.undo_stack.count() == undo_before + 1
        assert canvas1.legend.isVisible() is False
        area1.undo_stack.undo()
        assert canvas1.legend.isVisible() is True
        area1.undo_stack.redo()
        assert canvas1.legend.isVisible() is False
        area1.undo_stack.undo()

        # Persist named template into BOTH settings facade (INI via QSettingsStore) and file.
        saved = area1.save_template_as("s6-template")
        assert saved.ok, saved.issues
        saved_file = saved.path
        assert saved_file is not None and saved_file.is_file()
        assert "s6-template" in area1.templates.names()
        ctx1.settings.sync()

        expected_restored = area1.settings
        area1.shutdown()
        area1.close()
        shiboken6.delete(area1)

        # Simulate full application restart over the same INI file.
        ctx2: UiContext = build(app, ini)
        area2 = PlotsArea(ctx2)
        qtbot.addWidget(area2)
        area2.template_dir = template_dir
        assert area2.templates.names() == ("s6-template",)
        assert area2.load_template("s6-template") is True
        restored = area2.settings
        assert restored.title_text == expected_restored.title_text
        assert restored.x.title == "Elapsed" and restored.x.unit == "sec"
        assert restored.left_y.title == "Intensity"
        assert restored.grid.minor.visible is True and restored.grid.major.visible is True
        assert restored.fonts.title.size == 18.0 and restored.fonts.title.weight == "bold"
        assert restored.fonts.legend.italic is True
        assert restored.legend.visible is True and restored.legend.position == "outside_top"
        assert restored.legend.frame is False
        rc_a = next(c for c in restored.curves if c.id == "cur_a")
        assert rc_a.marker == "d" and rc_a.color_slot == 4 and rc_a.expression == "-log10(I / I0)"

        canvas2 = area2.canvases[0]
        assert (
            canvas2.plot_item.titleLabel.text == "Absorbance S6"
            or canvas2.plot_item.titleLabel.toPlainText() == "Absorbance S6"
        )
        assert canvas2.grid_minor_x.isVisible()
        # Pre-feed samples so live continuation math has history (restore does not persist samples).
        area2.ingest_series_samples(initial)
        qtbot.wait(80)
        # Add further live samples AFTER restart and assert canvas curve extends correctly.
        more = [(float(i), {"I": 0.1 * (i + 1), "I0": 1.0 + 0.05 * i}) for i in range(6, 10)]
        area2.ingest_series_samples(more)
        qtbot.wait(100)
        # Fresh controller after restart holds initial plus new samples (10 points).
        assert len(curve_arrays(canvas2.curves["cur_a"])[0]) == 10
        _, ys_after = curve_arrays(canvas2.curves["cur_a"])
        for idx in range(10):
            expected_a = -math.log10((0.1 * (idx + 1)) / (1.0 + 0.05 * idx))
            assert math.isclose(ys_after[idx], expected_a, rel_tol=0, abs_tol=1e-9)

        # Template file round-trip also restores settings on this area.
        assert area2.load_template_file(saved_file) is True
        assert area2.settings.title_text == "Absorbance S6"
        # Corrupt file falls back with issues and never raises.
        bad_file = tmp_path / "corrupt.json"
        bad_file.write_bytes(b'{"version": 999, "schema": "protobench.plot-template"}')
        assert area2.load_template_file(bad_file) is False
        assert area2.last_issues and area2.load_template("missing-name") is False
        area2.shutdown()
    finally:
        ctx1.translator.set_language("en")
        ctx1.themes.apply("light")


def test_s6_lazy_modules_not_loaded_by_plots_area_init_or_settings_toggle(tmp_path: Path) -> None:
    """Isolated interpreter: PlotsArea + panel toggle before plot load zero heavy modules."""
    import os
    import subprocess
    import sys
    import textwrap

    code = textwrap.dedent(
        """
        import sys
        from pathlib import Path
        from PySide6.QtWidgets import QApplication
        from protobench.app import build
        from protobench.presentation.areas.plots import PlotsArea
        app = QApplication([])
        ctx = build(app, Path(sys.argv[1]))
        area = PlotsArea(ctx)
        area.settings_toggle.click()
        area.settings_toggle.click()
        area.retranslate()
        area.shutdown()
        print("LOADED", "pyqtgraph" in sys.modules, "numpy" in sys.modules)
        """
    )
    done = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "s.ini")],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=60,
        env={k: v for k, v in os.environ.items() if k != "TMPDIR"},
        check=False,
    )
    assert done.returncode == 0, done.stderr[-1500:]
    assert "LOADED False False" in done.stdout
