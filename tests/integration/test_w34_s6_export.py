"""S6 second half: live A(t) plot, template restore, real export button -> PNG/SVG/PDF/CSV/XLSX."""

from __future__ import annotations

import csv
import math
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET

import openpyxl  # type: ignore[import-untyped]
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget
from pytestqt.qtbot import QtBot

from protobench.application.plot_templates import PlotTemplateStore
from protobench.domain.plot_settings import PlotSettings
from protobench.presentation.context import UiContext
from protobench.presentation.areas.plots import PlotsArea
from protobench.presentation.plots.export_dialog import ExportDialog

pytestmark = [pytest.mark.integration, pytest.mark.qt]


def _s6_model() -> PlotSettings:
    tree: dict[str, Any] = PlotSettings().to_dict()
    tree["title_text"] = "A(t) live"
    tree["x"]["title"] = "t"
    tree["x"]["unit"] = "s"
    tree["left_y"]["title"] = "Absorbance"
    tree["left_y"]["unit"] = "AU"
    tree["max_points"] = 5000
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


def _click(w: Any, button: Qt.MouseButton = Qt.MouseButton.LeftButton) -> None:
    assert isinstance(w, QWidget)
    QTest.mouseClick(w, button)


def _last_paths(dlg: ExportDialog) -> tuple[Path, ...]:
    assert dlg.last_summary is not None, dlg.last_error
    return dlg.last_summary.paths


def _select(combo: Any, value: object) -> None:
    idx = combo.findData(value)
    assert idx >= 0, value
    combo.setCurrentIndex(idx)


def _pixels_diverse(img: QImage) -> bool:
    colors: set[int] = set()
    non_white = 0
    w, h = img.width(), img.height()
    for x in range(2, max(3, w - 2), max(1, w // 80)):
        for y in range(2, max(3, h - 2), max(1, h // 60)):
            c = img.pixelColor(x, y)
            colors.add(c.rgba())
            if not (c.red() > 250 and c.green() > 250 and c.blue() > 250):
                non_white += 1
    return len(colors) >= 3 and non_white > 20


def test_s6_second_half_live_plot_template_and_real_export_button(
    qtbot: QtBot,
    ui_ctx: UiContext,
    tmp_path: Path,
    catalogues: dict[str, Any],
) -> None:
    area = PlotsArea(ui_ctx)
    area.template_dir = tmp_path / "templates"
    area.resize(1100, 700)
    area.show()
    qtbot.addWidget(area)
    try:
        assert area.export.isEnabled() is True
        assert area.export.toolTip() == ui_ctx.t("plots.export_tip")
        canvas = area.add_plot_widget(_s6_model())

        n = 1200
        feed = [(float(i), {"I": 0.2 + 0.001 * i, "I0": 1.0 + 0.0005 * i}) for i in range(n)]
        assert area.ingest_series_samples(feed) == 2 * n
        qtbot.wait(120)
        area.flush()

        # Tune grid, fonts, legend, axis titles via settings panel (PS S6).
        panel = area.settings_panel
        panel.minor_grid.setChecked(True)
        panel.title_edit.setText("Absorbance S6 export")
        panel.commit_now()
        panel.x_title.setText("Run time")
        panel.y_title.setText("Signal")
        panel.legend_frame.setChecked(True)
        panel.commit_now()
        area.flush()

        # Save template, mutate plot, restore template (S6 save/restore).
        saved_model = area.settings
        sr = area.save_template_as("s6_w34_tpl")
        assert sr.ok, sr.issues
        mutated = area.settings.to_dict()
        mutated["title_text"] = "changed later"
        area.apply_settings_no_undo(PlotSettings.from_dict(mutated))
        assert area.load_template("s6_w34_tpl") is True
        assert area.settings.title_text == saved_model.title_text
        assert area.settings.grid.minor.visible is saved_model.grid.minor.visible
        fresh_store = PlotTemplateStore(ui_ctx.settings)
        assert fresh_store.load("s6_w34_tpl").ok

        # Full stored controller buffers vs simulated decimated/short screen view.
        stored_i = canvas.series.points("cur_i")
        stored_a = canvas.series.points("cur_a")
        assert len(stored_i) == n and len(stored_a) == n
        for idx in (0, 100, n - 1):
            expected_a = -math.log10((0.2 + 0.001 * idx) / (1.0 + 0.0005 * idx))
            assert math.isclose(stored_a[idx][1], expected_a, abs_tol=1e-12)
        # Replace on-screen item data with a tiny subset; stored buffers stay complete.
        canvas.curves["cur_i"].setData([0.0, 1199.0], [0.2, 1.4])
        canvas.curves["cur_a"].setData([0.0], [0.7])

        # Real qtbot click on toolbar export button -> modal dialog on Image segment.
        _click(area.export, Qt.MouseButton.LeftButton)
        dlg = area.last_export_dialog
        assert isinstance(dlg, ExportDialog)
        assert dlg.isModal() and dlg.isVisible()
        assert dlg.current_segment == "image"
        assert dlg.seg_data_btn.text() == ui_ctx.t("plots.export_data_tab")
        ui_ctx.translator.set_language("ru")
        assert dlg.seg_data_btn.text() == "\u0414\u0430\u043d\u043d\u044b\u0435"
        assert dlg.seg_data_btn.text() == catalogues["ru"].messages["plots.export_data_tab"]
        ui_ctx.translator.set_language("en")

        # 1) Image segment -> PNG, SVG, PDF with print-white default (UX69).
        for fmt in ("png", "svg", "pdf"):
            _select(dlg.image_format_combo, fmt)
            assert str(dlg.bg_combo.currentData()) == "print"
            target = tmp_path / f"s6_plot.{fmt}"
            dlg.target_path_override = target
            dlg.last_summary = None
            _click(dlg.export_button, Qt.MouseButton.LeftButton)
            assert _last_paths(dlg) == (target,)
            raw = target.read_bytes()
            if fmt == "png":
                assert raw.startswith(b"\x89PNG\r\n\x1a\n")
                img = QImage(str(target))
                assert not img.isNull() and img.width() > 100 and img.height() > 100
                corner = img.pixelColor(0, 0)
                assert corner.red() == 255 and corner.green() == 255 and corner.blue() == 255
                assert _pixels_diverse(img), "PNG must contain rendered curves and axes"
            elif fmt == "svg":
                root = ET.parse(target).getroot()
                assert root.tag.endswith("svg")
                assert len(list(root.iter())) > 10
            else:
                assert raw.startswith(b"%PDF-")
                assert b"%%EOF" in raw[-64:]
                assert len(raw) > 2000

        # 2) Segment Data -> CSV layouts rows, long, aligned from full stored buffers.
        _click(dlg.seg_data_btn, Qt.MouseButton.LeftButton)
        assert dlg.current_segment == "data"
        assert dlg.data_format == "csv" and not dlg.csv_dialect_widget.isHidden()

        for layout_id in ("rows", "long", "aligned"):
            _select(dlg.layout_name_combo, layout_id)
            csv_path = tmp_path / f"s6_{layout_id}.csv"
            dlg.target_path_override = csv_path
            dlg.last_summary = None
            _click(dlg.export_button, Qt.MouseButton.LeftButton)
            qtbot.waitUntil(
                lambda: (
                    (dlg.last_summary is not None or dlg.last_error != "") and dlg.worker is None
                ),
                timeout=15000,
            )
            with open(csv_path, "r", encoding="utf-8", newline="") as f:
                got = list(csv.reader(f))
            assert got[0] != [] and "t_s" in got[0]
            if layout_id == "rows":
                assert got[0] == ["row", "t_s", "cur_i", "t_cur_i_s", "cur_a", "t_cur_a_s"]
                assert len(got) - 1 == n, (
                    "export must use full stored buffer, not 2-point screen view"
                )
                for idx, r in enumerate(got[1:]):
                    assert int(r[0]) == idx + 1
                    assert float(r[2]) == pytest.approx(stored_i[idx][1], abs=1e-12)
                    assert float(r[4]) == pytest.approx(stored_a[idx][1], abs=1e-12)
            elif layout_id == "long":
                assert got[0] == [
                    "t_s",
                    "series",
                    "value",
                    "unit",
                    "role",
                    "row",
                    "step",
                    "t_tx_s",
                    "t_rx_s",
                ]
                assert len(got) - 1 == 2 * n
            else:
                assert got[0][0] == "t_s" and got[0][-1] == "row_skew_ms"
                assert "cur_a" in got[0] and "cur_i" in got[0]

        # CSV delimiter + BOM dialect options (semicolon, BOM) with decimal dot.
        _select(dlg.layout_name_combo, "rows")
        _select(dlg.delimiter_combo, "semicolon")
        dlg.bom_check.setChecked(True)
        dialect_csv = tmp_path / "s6_dialect.csv"
        dlg.target_path_override = dialect_csv
        dlg.last_summary = None
        _click(dlg.export_button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: (dlg.last_summary is not None or dlg.last_error != "") and dlg.worker is None,
            timeout=15000,
        )
        raw_csv = dialect_csv.read_bytes()
        assert raw_csv.startswith(b"\xef\xbb\xbf")
        with open(dialect_csv, "r", encoding="utf-8-sig", newline="") as f:
            drows = list(csv.reader(f, delimiter=";"))
        assert drows[0][0] == "row" and len(drows) == n + 1
        assert float(drows[1][2]) == pytest.approx(stored_i[0][1], abs=1e-12)
        assert "," not in drows[1][2]

        # 3) Segment Data -> XLSX: delimiter/BOM hidden, data sheet + meta, no run.json sidecar.
        _select(dlg.data_format_combo, "xlsx")
        assert dlg.csv_dialect_widget.isHidden()
        xlsx_dir = tmp_path / "s6_xlsx_standalone"
        xlsx_dir.mkdir()
        dlg.target_path_override = xlsx_dir / "chosen"  # no extension -> auto-append .xlsx
        dlg.last_summary = None
        _click(dlg.export_button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(
            lambda: (dlg.last_summary is not None or dlg.last_error != "") and dlg.worker is None,
            timeout=15000,
        )
        final_xlsx = xlsx_dir / "chosen.xlsx"
        assert final_xlsx.is_file()
        assert sorted(p.name for p in xlsx_dir.iterdir()) == ["chosen.xlsx"]
        wb = openpyxl.load_workbook(final_xlsx, read_only=True, data_only=True)
        assert wb.sheetnames == ["rows", "meta"]
        xrows = list(wb["rows"].iter_rows(values_only=True))
        assert xrows[0] == ("row", "t_s", "cur_i", "t_cur_i_s", "cur_a", "t_cur_a_s")
        assert len(xrows) - 1 == n
        cell_v = xrows[10][2]
        assert isinstance(cell_v, (int, float)) and not isinstance(cell_v, bool)
        assert float(cell_v) == pytest.approx(stored_i[9][1], abs=1e-12)
        meta = {
            r[0]: r[1]
            for r in wb["meta"].iter_rows(values_only=True)
            if r[0] is not None and r[0] != "key"
        }
        assert (
            meta["layout"] == "rows" and meta["source"] == "plot" and meta["xlsx_meta_version"] == 1
        )

        dlg.close()
    finally:
        area.shutdown()
