"""Edge and native-dialog-path tests for W34 presentation export dialog/render."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QWidget
from pytestqt.qtbot import QtBot

from integration.w34_run_fixtures import build_run
from protobench.application.export_common import (
    ExportCancelledError,
    ExportOptions,
    ExportSummary,
)
from protobench.presentation.context import UiContext
from protobench.presentation.areas.plots import PlotsArea
from protobench.presentation.plots.export_dialog import ExportDialog
from protobench.presentation.plots.export_render import (
    ExportThread,
    render_plot_image,
    stop_threads,
)
from protobench.application.settings import app_keys
from protobench.application.plot_templates import SaveResult
from protobench.domain.plot_settings import PlotSettings

pytestmark = pytest.mark.qt


def _click(w: QWidget) -> None:
    QTest.mouseClick(w, Qt.MouseButton.LeftButton)


def _field_model() -> PlotSettings:
    from protobench.domain.plot_settings import CurveSettings

    return PlotSettings(curves=(CurveSettings(id="c_i", field="I", title="I"),))


def test_native_get_save_file_name_paths_and_cancel(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    area = PlotsArea(ui_ctx)
    area.resize(800, 600)
    area.show()
    qtbot.addWidget(area)
    area.add_plot_widget(_field_model())
    area.ingest_series_samples([(float(i), {"I": 1.0 + i}) for i in range(10)])
    qtbot.wait(60)
    area.flush()

    # Native Save-As path without extension -> suffix appended for image and data.
    picked_paths: list[tuple[str, str, str]] = []
    next_return: list[tuple[str, str]] = [("", "")]

    def fake_save(
        parent: QWidget | None, caption: str, directory: str, filter_str: str
    ) -> tuple[str, str]:
        picked_paths.append((caption, directory, filter_str))
        return next_return[0]

    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(fake_save))

    # Cancel dialog with "" -> no file written and no summary.
    img_dlg = area.export_dialog(initial_segment="image")
    assert isinstance(img_dlg, ExportDialog)
    next_return[0] = ("", "")
    _click(img_dlg.export_button)
    assert img_dlg.last_summary is None and picked_paths
    assert img_dlg._choose_file_target() is None

    png_base = tmp_path / "native_pic"
    next_return[0] = (str(png_base), "")
    _click(img_dlg.export_button)
    assert (tmp_path / "native_pic.png").is_file()
    img_dlg.close()

    data_dlg = area.export_dialog(initial_segment="data")
    assert isinstance(data_dlg, ExportDialog)
    data_dlg.data_format_combo.setCurrentIndex(data_dlg.data_format_combo.findData("xlsx"))
    xlsx_base = tmp_path / "native_book"
    next_return[0] = (str(xlsx_base), "")
    _click(data_dlg.export_button)
    qtbot.waitUntil(
        lambda: (
            (data_dlg.last_summary is not None or data_dlg.last_error != "")
            and data_dlg.worker is None
        ),
        timeout=10000,
    )
    assert data_dlg.last_error == "" and (tmp_path / "native_book.xlsx").is_file()
    data_dlg.close()

    tpl_dlg = area.export_dialog(initial_segment="template")
    assert isinstance(tpl_dlg, ExportDialog)
    tpl_base = tmp_path / "native_tpl"
    next_return[0] = (str(tpl_base), "")
    _click(tpl_dlg.export_button)
    assert (tmp_path / "native_tpl.json").is_file()
    assert tpl_dlg.status_label.text() == ui_ctx.t(
        "plots.export_done_template", path=str(tmp_path / "native_tpl.json")
    )
    tpl_dlg.close()


def test_dialog_error_branches_and_public_area_helpers(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    area = PlotsArea(ui_ctx)
    area.template_dir = tmp_path / "tpls"
    area.resize(800, 600)
    area.show()
    qtbot.addWidget(area)
    area.add_plot_widget(_field_model())
    area.ingest_series_samples([(float(i), {"I": 1.0 + i}) for i in range(10)])
    qtbot.wait(60)
    area.flush()

    dlg_bad = ExportDialog(ui_ctx, plot_source=None)
    qtbot.addWidget(dlg_bad)
    with pytest.raises(ValueError):
        dlg_bad.set_segment("nope")

    no_area_dlg = ExportDialog(ui_ctx, plot_source=None)
    qtbot.addWidget(no_area_dlg)
    no_area_dlg.set_segment("template")
    no_area_dlg.start_export()
    assert no_area_dlg.last_error != ""

    area_dlg = ExportDialog(ui_ctx, plot_area=area)
    qtbot.addWidget(area_dlg)
    area_dlg.show()
    area_dlg.set_segment("template")
    area_dlg.template_name_edit.setText("valid_name")
    _click(area_dlg.template_save_btn)
    assert area_dlg.template_status_label.text()
    monkeypatch.setattr(area, "save_template_as", lambda _n: SaveResult(ok=False))
    _click(area_dlg.template_save_btn)
    assert area_dlg.template_status_label.text()

    monkeypatch.setattr(area, "save_template_to_file", lambda _p: False)
    area_dlg.template_name_edit.setText("valid_name")
    area_dlg.target_path_override = tmp_path / "fail_tpl.json"
    area_dlg.start_export()
    assert area_dlg.last_error != ""

    # Delimiter fallback branch when token invalid.
    area_dlg.delimiter_combo.setItemData(0, "invalid_token")
    area_dlg.delimiter_combo.setCurrentIndex(0)
    area_dlg.persist_settings()
    assert ui_ctx.settings.get(app_keys.EXPORT_DELIMITER) == "comma"

    assert area_dlg.current_segment in ("image", "data", "template")

    # PlotsArea public synchronous helpers.
    img = area.export_image(tmp_path / "helper_img.svg", image_format="svg")
    assert isinstance(img, ExportSummary) and (tmp_path / "helper_img.svg").is_file()
    csv_res = area.export_data(
        tmp_path / "helper_data", format="csv", options=ExportOptions(layout="rows")
    )
    assert csv_res.rows_written > 0 and (tmp_path / "helper_data.csv").is_file()
    run_dir = build_run(tmp_path / "run_src")
    x_res = area.export_data(tmp_path / "helper_run.xlsx", format="xlsx", run_dir=run_dir)
    assert Path(x_res.paths[0]).is_file()

    # No-canvas area image helper raises ValueError.
    empty_area = PlotsArea(ui_ctx)
    qtbot.addWidget(empty_area)
    with pytest.raises(ValueError):
        empty_area.export_image(tmp_path / "no_img.png")
    area_dlg.close()
    no_area_dlg.close()


def test_render_image_sizes_backgrounds_and_failure_safety(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench import lazy

    pg = lazy.pyqtgraph()
    w = pg.PlotWidget()
    w.resize(400, 300)
    item = w.getPlotItem()
    item.plot([0, 1, 2], [1, 3, 2])
    w.show()
    qtbot.addWidget(w)

    png_p = tmp_path / "sized.png"
    render_plot_image(item, png_p, image_format=".PNG", background="screen", width=320, height=240)
    im = QImage(str(png_p))
    assert im.width() == 320 and im.height() == 240

    svg_p = tmp_path / "sized.svg"
    render_plot_image(item, svg_p, image_format="svg", width=400, height=300)
    assert svg_p.read_bytes().startswith(b"<?xml")

    with pytest.raises(ValueError):
        render_plot_image(item, tmp_path / "bad.bmp", image_format="bmp")
    with pytest.raises(ValueError):
        render_plot_image(item, tmp_path / "bad2.png", background="neon")

    # Exporter writes nothing -> atomic wrapper refuses empty file and keeps target intact.
    target = tmp_path / "protected_target.png"
    target.write_bytes(b"KEEP-PNG")
    ex_mod = importlib.import_module("pyqtgraph.exporters")
    real_ie = ex_mod.ImageExporter

    class EmptyExporter:
        def __init__(self, it: Any) -> None:
            self.params: dict[str, Any] = {"width": 640, "height": 480}

        def export(self, fileName: str | None = None) -> None:
            return None

    monkeypatch.setattr(ex_mod, "ImageExporter", EmptyExporter)
    with pytest.raises(RuntimeError, match="empty file"):
        render_plot_image(item, target, image_format="png")
    assert target.read_bytes() == b"KEEP-PNG"
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".")]
    monkeypatch.setattr(ex_mod, "ImageExporter", real_ie)


def test_export_thread_signals_and_cancel_flags(qtbot: QtBot) -> None:
    # Synchronous run() calls cover signal emission branches deterministically.
    t1 = ExportThread(lambda _p, _c: ExportSummary(paths=(), folder=Path("."), format="csv"))
    got_ok: list[Any] = []
    t1.succeeded.connect(lambda s: got_ok.append(s))
    t1.run()
    assert len(got_ok) == 1 and t1.is_cancel_requested() is False
    t1.cancel()
    assert t1.is_cancel_requested() is True

    t2 = ExportThread(lambda _p, _c: (_ for _ in ()).throw(ExportCancelledError("stop")))
    got_cancel: list[Any] = []
    t2.cancelled.connect(lambda: got_cancel.append(1))
    t2.run()
    assert got_cancel == [1]

    t3 = ExportThread(lambda _p, _c: (_ for _ in ()).throw(RuntimeError("boom message")))
    got_err: list[str] = []
    t3.failed.connect(lambda s: got_err.append(s))
    t3.run()
    assert got_err == ["boom message"]

    def prog_job(prog: Any, _cancel: Any) -> ExportSummary:
        prog(2, 10)
        return ExportSummary(paths=(), folder=Path("."), format="csv", rows_written=2)

    t4 = ExportThread(prog_job)
    prog_vals: list[tuple[int, int]] = []
    t4.progress_changed.connect(lambda d, tot: prog_vals.append((d, tot)))
    t4.run()
    assert prog_vals == [(2, 10)]
    stop_threads([t1, t2, t3, t4], timeout_ms=1000)
