"""Real-widget tests for W34 export dialog: 3 segments, i18n, settings, worker, stress."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

import pytest
from support import needs_symlinks
import shiboken6
from PySide6.QtCore import QThread, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
)
from pytestqt.qtbot import QtBot

from integration.w34_run_fixtures import build_run
from protobench.application.export_layouts import PlotSeriesSource
from protobench.application.settings import app_keys
from protobench.domain.plot_settings import PlotSettings
from protobench.presentation.context import UiContext
from protobench.presentation.areas.plots import PlotsArea
from protobench.application.export_xlsx import export_plot_data as real_plot_export
from protobench.presentation.plots.export_dialog import ExportDialog
from protobench.presentation.plots.export_render import ExportThread

pytestmark = pytest.mark.qt

RU_DATA_TAB = "\u0414\u0430\u043d\u043d\u044b\u0435"
RU_SUBMIT = "\u042d\u043a\u0441\u043f\u043e\u0440\u0442\u0438\u0440\u043e\u0432\u0430\u0442\u044c"
RU_CANCEL = "\u041e\u0442\u043c\u0435\u043d\u0430"
RU_TEMPLATE_TAB = "\u0428\u0430\u0431\u043b\u043e\u043d \u0433\u0440\u0430\u0444\u0438\u043a\u0430"
RU_IMAGE_TAB = "\u0418\u0437\u043e\u0431\u0440\u0430\u0436\u0435\u043d\u0438\u0435"


def _make_source(n: int = 300) -> PlotSeriesSource:
    pts_a = tuple((i * 0.01, float(i) * -0.25) for i in range(n))
    pts_b = tuple((i * 0.01, float(i) * 0.5 + 1.0) for i in range(n))
    return PlotSeriesSource(
        series={"sig_a": pts_a, "sig_b": pts_b},
        units={"sig_a": "AU", "sig_b": "K"},
        roles={"sig_a": "det", "sig_b": "temp"},
        series_order=("sig_a", "sig_b"),
        title="PlotA",
    )


def _mouse_click(widget: Any, button: Qt.MouseButton = Qt.MouseButton.LeftButton) -> None:
    from PySide6.QtWidgets import QWidget

    assert isinstance(widget, QWidget)
    QTest.mouseClick(widget, button)


def _key_click(widget: Any, key: Qt.Key) -> None:
    from PySide6.QtWidgets import QWidget

    assert isinstance(widget, QWidget)
    QTest.keyClick(widget, key)


def _make_area(qtbot: QtBot, ctx: UiContext, tmp_path: Path) -> PlotsArea:
    area = PlotsArea(ctx)
    area.template_dir = tmp_path / "templates"
    area.resize(900, 640)
    area.show()
    qtbot.addWidget(area)
    model = PlotSettings()
    canvas = area.add_plot_widget(model)
    area.ingest_series_samples([(i * 0.1, {"I": 1.0 + i * 0.1}) for i in range(20)])
    qtbot.wait(60)
    area.flush()
    assert canvas is not None
    return area


def _select_combo_data(combo: QComboBox, value: object) -> None:
    idx = combo.findData(value)
    assert idx >= 0, value
    combo.setCurrentIndex(idx)


def _leftover_tmp(folder: Path) -> list[Path]:
    return [p for p in folder.iterdir() if p.name.startswith(".") and p.name.endswith(".tmp")]


def test_three_segments_clicks_csv_dialects_and_template_flow(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path
) -> None:
    area = _make_area(qtbot, ui_ctx, tmp_path)
    source = _make_source(50)
    dlg = ExportDialog(ui_ctx, plot_area=area, plot_source=source, parent=area)
    qtbot.addWidget(dlg)
    dlg.show()

    assert dlg.isModal() and dlg.windowModality() == Qt.WindowModality.ApplicationModal
    assert dlg.current_segment == "image"
    _mouse_click(dlg.seg_data_btn, Qt.MouseButton.LeftButton)
    assert dlg.current_segment == "data" and dlg.stack.currentWidget() is dlg.data_page
    assert dlg.data_format == "csv" and dlg.layout_name == "rows"
    assert not dlg.csv_dialect_widget.isHidden()

    _select_combo_data(dlg.data_format_combo, "xlsx")
    assert dlg.csv_dialect_widget.isHidden() and not dlg.csv_dialect_widget.isEnabled()
    assert dlg.layout_name_combo.isEnabled()

    _select_combo_data(dlg.layout_name_combo, "aligned")
    assert not dlg.aligned_widget.isHidden()
    assert not dlg.value_times_check.isEnabled()
    _select_combo_data(dlg.method_combo, "nearest")
    assert dlg.method_combo.currentData() == "nearest"
    assert dlg.max_gap_spin.value() > 0
    _select_combo_data(dlg.method_combo, "auto")

    _select_combo_data(dlg.layout_name_combo, "long")
    assert not dlg.value_times_check.isEnabled()
    _select_combo_data(dlg.data_format_combo, "csv")
    assert not dlg.csv_dialect_widget.isHidden()

    _mouse_click(dlg.seg_template_btn, Qt.MouseButton.LeftButton)
    assert dlg.current_segment == "template"
    name = "w34_dialog_tpl"
    dlg.template_name_edit.setText(name)
    _mouse_click(dlg.template_save_btn, Qt.MouseButton.LeftButton)
    assert name in area.templates.names()
    assert ui_ctx.t("plots.export_template_saved", name=name) in dlg.status_label.text()

    tpl_target = tmp_path / "exported_tpl.json"
    dlg.target_path_override = tpl_target
    _mouse_click(dlg.export_button, Qt.MouseButton.LeftButton)
    assert dlg.last_summary is not None and dlg.last_summary.format == "template"
    assert tpl_target.is_file()
    from protobench.application.plot_templates import load_template_file

    loaded = load_template_file(tpl_target)
    assert loaded.ok
    assert loaded.settings.title_text == area.settings.title_text

    _mouse_click(dlg.seg_image_btn, Qt.MouseButton.LeftButton)
    assert dlg.current_segment == "image"
    dlg.close()


def test_ru_en_labels_retranslate_escape_and_no_untranslated_buttons(
    qtbot: QtBot,
    ui_ctx: UiContext,
    tmp_path: Path,
    catalogues: dict[str, Any],
) -> None:
    source = _make_source(20)
    ui_ctx.translator.set_language("ru")
    try:
        dlg = ExportDialog(ui_ctx, plot_source=source)
        qtbot.addWidget(dlg)
        dlg.show()
        assert dlg.windowTitle() == ui_ctx.t("plots.export_dialog_title")
        assert (
            dlg.seg_data_btn.text()
            == RU_DATA_TAB
            == catalogues["ru"].messages["plots.export_data_tab"]
        )
        assert dlg.seg_image_btn.text() == RU_IMAGE_TAB
        assert dlg.seg_template_btn.text() == RU_TEMPLATE_TAB
        assert dlg.export_button.text() == RU_SUBMIT
        assert dlg.cancel_button.text() == RU_CANCEL

        # Every button in the dialog (incl. progress/cancel/template) uses translated text.
        for b in dlg.findChildren(QPushButton):
            assert b.text() != ""
            assert b.text() not in (
                "OK",
                "&OK",
                "Save",
                "&Save",
                "Yes",
                "&Yes",
                "Cancel",
                "&Cancel",
            )
            assert b.accessibleName()

        # Change selections then live-retranslate to en while open: selections preserved.
        dlg.set_segment("data")
        _select_combo_data(dlg.data_format_combo, "xlsx")
        _select_combo_data(dlg.layout_name_combo, "long")
        dlg.value_times_check.setChecked(False)
        gap_before = dlg.max_gap_spin.value()
        ui_ctx.translator.set_language("en")
        assert dlg.seg_data_btn.text() == "Data"
        assert dlg.export_button.text() == "Export" and dlg.cancel_button.text() == "Cancel"
        assert dlg.data_format == "xlsx" and dlg.layout_name == "long"
        assert dlg.value_times_check.isChecked() is False
        assert dlg.max_gap_spin.value() == gap_before

        # Switch back to ru and check Escape: no side effects on settings or target file.
        ui_ctx.translator.set_language("ru")
        target = tmp_path / "untouched.csv"
        sentinel = b"UNTOUCHED-BY-ESCAPE"
        target.write_bytes(sentinel)
        dlg.target_path_override = target
        layout_setting_before = ui_ctx.settings.get(app_keys.EXPORT_LAYOUT)
        _key_click(dlg, Qt.Key.Key_Escape)
        QApplication.processEvents()
        assert not dlg.isVisible()
        assert ui_ctx.settings.get(app_keys.EXPORT_LAYOUT) == layout_setting_before
        assert target.read_bytes() == sentinel
        dlg.close()
    finally:
        ui_ctx.translator.set_language("en")


def test_settings_facade_persistence_across_instances(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path
) -> None:
    source = _make_source(30)
    dlg1 = ExportDialog(ui_ctx, plot_source=source)
    qtbot.addWidget(dlg1)
    dlg1.show()
    dlg1.set_segment("data")
    folder1 = tmp_path / "last_export_dir"
    folder1.mkdir()
    target = folder1 / "persisted.csv"
    dlg1.target_path_override = target
    _select_combo_data(dlg1.layout_name_combo, "long")
    _select_combo_data(dlg1.delimiter_combo, "semicolon")
    dlg1.bom_check.setChecked(True)
    dlg1.value_times_check.setChecked(False)
    _select_combo_data(dlg1.data_format_combo, "csv")
    _mouse_click(dlg1.export_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: dlg1.last_summary is not None and dlg1.worker is None, timeout=10000)
    assert target.is_file()
    raw = target.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    dlg1.close()

    dlg2 = ExportDialog(ui_ctx, plot_source=source)
    qtbot.addWidget(dlg2)
    assert dlg2.data_format == "csv" and dlg2.layout_name == "long"
    assert dlg2.bom_check.isChecked() is True
    assert dlg2.value_times_check.isChecked() is False
    assert dlg2.delimiter_combo.currentData() == "semicolon"
    assert ui_ctx.settings.get(app_keys.EXPORT_LAST_FOLDER) == str(folder1)
    ui_ctx.settings.sync()
    ini_text = ui_ctx.settings_path.read_text(encoding="utf-8")
    assert "export_layout=long" in ini_text and "[plots]" in ini_text
    dlg2.close()


def test_accessible_names_and_adaptive_layout(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path
) -> None:
    source = _make_source(10)
    ui_ctx.translator.set_language("ru")
    dlg = ExportDialog(ui_ctx, plot_source=source)
    qtbot.addWidget(dlg)
    dlg.show()
    try:
        for cls in (QComboBox, QCheckBox, QLineEdit, QDoubleSpinBox, QPushButton, QProgressBar):
            for w in dlg.findChildren(cls):
                if cls is QLineEdit and isinstance(w.parentWidget(), QDoubleSpinBox):
                    continue
                assert w.accessibleName(), (cls.__name__, w.objectName())
                assert w.maximumWidth() == 16777215
        for size in ((520, 640), (1400, 900)):
            dlg.resize(*size)
            QApplication.processEvents()
            assert dlg.layout() is not None
            assert dlg.minimumSizeHint().width() <= 600
    finally:
        ui_ctx.translator.set_language("en")
        dlg.close()


def test_worker_progress_heartbeat_cancel_completion_and_shutdown(
    qtbot: QtBot,
    ui_ctx: UiContext,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    area = _make_area(qtbot, ui_ctx, tmp_path)
    source = _make_source(120_000)
    dlg = ExportDialog(ui_ctx, plot_area=area, plot_source=source, parent=area)
    qtbot.addWidget(dlg)
    dlg.show()
    dlg.set_segment("data")
    _select_combo_data(dlg.layout_name_combo, "long")
    _select_combo_data(dlg.data_format_combo, "csv")

    target = tmp_path / "big_out.csv"
    sentinel = b"PREEXISTING-SENTINEL-12345"
    target.write_bytes(sentinel)
    dlg.target_path_override = target

    real_export = real_plot_export
    started_threads: list[ExportThread] = []
    real_start = ExportThread.start

    def tracking_start(
        self: ExportThread, priority: QThread.Priority = QThread.Priority.InheritPriority
    ) -> None:
        started_threads.append(self)
        real_start(self, priority)

    monkeypatch.setattr(ExportThread, "start", tracking_start)

    def slow_export(*args: Any, **kwargs: Any) -> Any:
        inner_p = kwargs.get("progress")
        inner_c = kwargs.get("cancel_check")

        def p_cb(done: int, total: int) -> None:
            if inner_p is not None:
                inner_p(done, total)
            time.sleep(0.004)

        def c_cb() -> bool:
            time.sleep(0.0004)
            if inner_c is not None:
                return bool(inner_c())
            return False

        kwargs["progress"] = p_cb
        kwargs["cancel_check"] = c_cb
        return real_export(*args, **kwargs)

    monkeypatch.setattr("protobench.presentation.plots.export_dialog.export_plot_data", slow_export)

    ticks: list[float] = []
    timer = QTimer(dlg)
    timer.setInterval(10)
    timer.timeout.connect(lambda: ticks.append(time.monotonic()))
    bar_values: list[int] = []
    dlg.progress_bar.valueChanged.connect(bar_values.append)

    timer.start(10)
    _mouse_click(dlg.export_button, Qt.MouseButton.LeftButton)
    assert dlg.worker is not None and dlg.worker.isRunning()
    qtbot.waitUntil(lambda: len(dlg.progress_events) >= 5, timeout=6000)
    t_mark = len(ticks)
    qtbot.wait(80)
    ticks_during = len(ticks) - t_mark
    assert ticks_during >= 3 and timer.isActive(), (
        f"GUI heartbeat timer ticks during export: {ticks_during}"
    )

    _mouse_click(dlg.cancel_job_btn, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: dlg.was_cancelled and dlg.worker is None, timeout=8000)
    timer.stop()
    assert target.read_bytes() == sentinel
    assert _leftover_tmp(tmp_path) == []
    assert dlg.status_label.text() == ui_ctx.t("plots.export_cancelled")

    # Completion path (normal speed).
    monkeypatch.setattr("protobench.presentation.plots.export_dialog.export_plot_data", real_export)
    target2 = tmp_path / "complete_out.csv"
    dlg.target_path_override = target2
    _mouse_click(dlg.export_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(
        lambda: (dlg.last_summary is not None or dlg.last_error != "") and dlg.worker is None,
        timeout=20000,
    )
    assert dlg.last_summary is not None
    assert dlg.last_summary.rows_written == 240_000
    assert dlg.last_error == "", dlg.last_error
    assert target2.is_file()
    expected_text = ui_ctx.t(
        "plots.export_done_summary", rows=240_000, dropped=dlg.last_summary.dropped_samples
    )
    assert dlg.status_label.text() == expected_text
    assert not dlg.open_folder_btn.isHidden() and dlg.open_folder_btn.text() == ui_ctx.t(
        "plots.export_open_folder"
    )

    opened_urls: list[QUrl] = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened_urls.append(url))
    _mouse_click(dlg.open_folder_btn, Qt.MouseButton.LeftButton)
    assert opened_urls == [QUrl.fromLocalFile(str(tmp_path))]
    # Settings persisted only on completion (last folder and layout/format).
    assert ui_ctx.settings.get(app_keys.EXPORT_LAST_FOLDER) == str(tmp_path)

    # Shutdown with a running worker cancels and joins cleanly (0 leftover threads).
    target3 = tmp_path / "third.csv"
    dlg.target_path_override = target3
    monkeypatch.setattr("protobench.presentation.plots.export_dialog.export_plot_data", slow_export)
    _mouse_click(dlg.export_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(
        lambda: len(started_threads) >= 3 and started_threads[-1].isRunning(), timeout=5000
    )
    area.shutdown()
    dlg.cleanup()
    assert all(not shiboken6.isValid(t) or not t.isRunning() for t in started_threads), (
        "all worker threads joined"
    )
    assert _leftover_tmp(tmp_path) == []


def test_run_preset_dialog_xlsx_and_folder_bundle(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path
) -> None:
    run_dir = build_run(tmp_path / "run_data")
    area = _make_area(qtbot, ui_ctx, tmp_path)
    dlg = area.export_dialog(preset="run", run_dir=run_dir, modal=False)
    assert isinstance(dlg, ExportDialog)
    assert dlg.current_segment == "data" and dlg.layout_name == "rows" and dlg.data_format == "csv"
    assert dlg.bundle_check.isVisibleTo(dlg) or not dlg.bundle_check.isHidden()

    target = tmp_path / "run_export_single" / "chosen"
    dlg.target_path_override = target
    _select_combo_data(dlg.data_format_combo, "xlsx")
    _mouse_click(dlg.export_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(
        lambda: (dlg.last_summary is not None or dlg.last_error != "") and dlg.worker is None,
        timeout=15000,
    )
    assert dlg.last_error == "", dlg.last_error
    final_xlsx = target.with_name(target.name + ".xlsx")
    assert final_xlsx.is_file()
    assert not (final_xlsx.parent / "run.json").exists()
    import openpyxl  # type: ignore[import-untyped]

    wb = openpyxl.load_workbook(final_xlsx, read_only=True, data_only=True)
    assert wb.sheetnames == ["rows", "meta"]

    # Folder bundle from the same dialog keeps run.json and includes optional xlsx.
    bundle_dir = tmp_path / "run_bundle_folder"
    dlg.target_path_override = bundle_dir
    dlg.bundle_check.setChecked(True)
    _mouse_click(dlg.export_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(
        lambda: dlg.last_summary is not None and dlg.last_summary.format == "bundle", timeout=15000
    )
    qtbot.waitUntil(lambda: dlg.worker is None, timeout=5000)
    assert (bundle_dir / "run.json").is_file()
    assert (bundle_dir / "rows.xlsx").is_file()
    assert not (bundle_dir / "journal.jsonl").is_symlink()


@pytest.mark.parametrize("use_link", [False, pytest.param(True, marks=needs_symlinks)])
def test_no_stray_qmessagebox_default_buttons_and_error_path(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path, use_link: bool
) -> None:
    source = _make_source(10)
    ui_ctx.translator.set_language("ru")
    try:
        dlg = ExportDialog(ui_ctx, plot_source=source)
        qtbot.addWidget(dlg)
        dlg.show()
        dlg.set_segment("data")
        # A directory at the file path is also invalid on systems without symlinks.
        real = tmp_path / "real.csv"
        real.write_bytes(b"keep")
        link = tmp_path / "link.csv"
        if use_link:
            link.symlink_to(real)
        else:
            link.mkdir()
        dlg.target_path_override = link
        _mouse_click(dlg.export_button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: dlg.last_error != "" and dlg.worker is None, timeout=10000)
        assert dlg.status_label.text() == dlg.last_error
        assert ui_ctx.t("plots.export_failed_summary", error="x")[:5] == dlg.last_error[:5]
        assert real.read_bytes() == b"keep"
        for box in dlg.findChildren(QMessageBox):
            for b in box.buttons():
                assert b.text() not in ("OK", "&OK", "Save", "Yes")
        dlg.close()
    finally:
        ui_ctx.translator.set_language("en")


_STRESS_SCRIPT = """
import os, sys
from pathlib import Path
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
from protobench.app import build
from protobench.domain.plot_settings import CurveSettings, PlotSettings
from protobench.presentation.areas.plots import PlotsArea

out_dir = Path(sys.argv[1])
ini = out_dir / "cfg.ini"
app = QApplication(sys.argv[:1])
ctx = build(app, ini)
area = PlotsArea(ctx)
area.resize(800, 600)
area.show()
area.add_plot_widget(PlotSettings(curves=(CurveSettings(id="I", title="I", field="I"),)))
area.flush()

def on_fail(e):
    sys.stderr.write("EXPORT_ERR: " + str(e) + chr(10))
    sys.stderr.flush()
    os._exit(5)

def finish(dlg):
    area.export_image(out_dir / "img.png", image_format="png")
    dlg.reject()
    area.shutdown()
    app.quit()

def run_one():
    area.export.click()
    dlg = area.last_export_dialog
    dlg.set_segment("data")
    dlg.target_path_override = out_dir / "data_out.xlsx"
    idx = dlg.data_format_combo.findData("xlsx")
    dlg.data_format_combo.setCurrentIndex(idx)
    dlg.export_completed.connect(lambda _s: finish(dlg))
    dlg.export_failed.connect(on_fail)
    dlg.export_button.click()

watchdog = QTimer()
watchdog.setSingleShot(True)
watchdog.timeout.connect(lambda: os._exit(9))
watchdog.start(12000)
QTimer.singleShot(0, run_one)
rc = app.exec()
os._exit(rc)
"""


def test_qt_export_15x_fresh_process_exit_stress(tmp_path: Path) -> None:
    rcs: list[int] = []
    for i in range(15):
        sub = tmp_path / f"p{i}"
        sub.mkdir()
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        done = subprocess.run(
            [sys.executable, "-c", _STRESS_SCRIPT, str(sub)],
            cwd=str(Path(__file__).resolve().parents[2]),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        rcs.append(done.returncode)
        assert done.returncode == 0, (i, done.returncode, done.stderr[-1500:])
    assert rcs == [0] * 15
