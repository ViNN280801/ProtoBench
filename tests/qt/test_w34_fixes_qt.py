"""Qt regression tests for W34 review findings W34-R1, R4, R5, R6, R7, R9 and helpers."""

from __future__ import annotations

import gc
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QLocale, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog
from pytestqt.qtbot import QtBot

from integration.w34_run_fixtures import build_run
from protobench.application.export_common import ExportOptions, ExportSummary
from protobench.application.export_layouts import PlotSeriesSource, write_csv_rows
from protobench.domain.plot_settings import PlotSettings
from protobench.presentation.context import UiContext
from protobench.presentation.areas.plots import PlotsArea
from protobench.presentation.plots import export_dialog as dlg_mod
from protobench.presentation.plots.export_dialog import ExportDialog

pytestmark = pytest.mark.qt


def _rss_kib() -> int:
    psutil = importlib.import_module("psutil")
    return int(psutil.Process().memory_info().rss) // 1024


def _pump(ms: float = 30) -> None:
    app = QApplication.instance()
    assert app is not None
    end = time.monotonic() + ms / 1000.0
    while time.monotonic() < end:
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        time.sleep(0.003)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _make_area(qtbot: QtBot, ctx: UiContext, tmp_path: Path, with_plot: bool = False) -> PlotsArea:
    area = PlotsArea(ctx, on_not_implemented=None)
    area.template_dir = tmp_path / "tpls"
    area.resize(800, 600)
    area.show()
    qtbot.addWidget(area)
    if with_plot:
        area.add_plot_widget(PlotSettings())
        area.ingest_series_samples([(float(i) * 0.05, {"I": 1.0 + i * 0.2}) for i in range(60)])
        area.flush()
    _pump(30)
    return area


def _select_data(combo: Any, value: object) -> None:
    idx = combo.findData(value)
    assert idx >= 0, (value, combo.count())
    combo.setCurrentIndex(idx)


def _source(n: int = 300, offset: float = 0.0) -> PlotSeriesSource:
    return PlotSeriesSource(
        series={
            "a": tuple((i * 0.01 + offset, float(i) * 0.5) for i in range(n)),
            "b": tuple((i * 0.01, -float(i) * 0.25) for i in range(n)),
        },
        title="PlotFix",
        series_order=("a", "b"),
    )


def test_r1_dialog_60_cycles_destroyed_low_rss_modal_and_direct(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path
) -> None:
    area = _make_area(qtbot, ui_ctx, tmp_path)
    src = _source(50)

    def cycle_once(dlg: ExportDialog) -> None:
        dlg.close()
        _pump(15)
        gc.collect()

    for _ in range(6):
        cycle_once(area.export_dialog(modal=False))
    gc.collect()
    _pump(20)
    rss0 = _rss_kib()
    kids0 = len(area.findChildren(QDialog))
    assert kids0 == 0 and area._export_dialogs == []

    for i in range(60):
        if i % 3 == 0:
            dlg = area.open_export_dialog()
        elif i % 3 == 1:
            dlg = area.export_dialog(modal=False)
        else:
            dlg = ExportDialog(ui_ctx, plot_source=src, parent=area)
            dlg.show()
        cycle_once(dlg)
        assert not shiboken6.isValid(dlg)

    gc.collect()
    _pump(20)
    rss1 = _rss_kib()
    kids1 = len(area.findChildren(QDialog))
    rss_delta_kib = rss1 - rss0
    assert kids1 == 0, f"retained QDialog C++ children: {kids1}"
    assert area._export_dialogs == []
    assert rss_delta_kib < 15 * 1024, f"RSS growth KiB: {rss_delta_kib}"

    # Modal exec() path: deferred delete runs after exec returns, safe for caller.
    for k in range(20):

        def closer(k: int = k) -> None:
            d = area.last_export_dialog
            if d is not None and shiboken6.isValid(d):
                if k % 2 == 0:
                    d.accept()
                else:
                    d.close()

        QTimer.singleShot(5, closer)
        dlg_m = area.export_dialog(modal=True)
        assert shiboken6.isValid(dlg_m)  # C++ object not deleted before exec() returns
        assert dlg_m.layout_name in ("rows", "long", "aligned")
        _pump(15)
        assert not shiboken6.isValid(dlg_m)
        assert len(area.findChildren(QDialog)) == 0
        assert area._export_dialogs == []
        assert area.isVisible()

    area.shutdown()


def test_r4_dialog_progress_bar_csv_120k_and_plot_rows_xlsx(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path
) -> None:
    area = _make_area(qtbot, ui_ctx, tmp_path)
    src = _source(120_000)
    dlg = area.export_dialog(plot_source=src, initial_segment="data", modal=False)
    assert dlg in area._export_dialogs
    _select_data(dlg.data_format_combo, "csv")
    _select_data(dlg.layout_name_combo, "rows")
    target_csv = tmp_path / "csv120k.csv"
    dlg.target_path_override = target_csv
    QTest.mouseClick(dlg.export_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: dlg.worker is None and dlg.last_summary is not None, timeout=20000)
    assert dlg.progress_bar.value() == 100
    assert dlg.last_summary is not None and dlg.last_summary.rows_written == 120_000
    evs = list(dlg.progress_events)
    assert evs[-1][0] == evs[-1][1] == 120_000
    assert all(d < t for d, t in evs[:-1])
    assert dlg.last_summary is not None

    # Plot rows XLSX with >400 rows emits multiple increasing intermediate percents.
    dlg2 = area.export_dialog(
        plot_source=_source(400, offset=0.0004), initial_segment="data", modal=False
    )
    dlg2.target_path_override = tmp_path / "rows_xlsx400.xlsx"
    _select_data(dlg2.data_format_combo, "xlsx")
    _select_data(dlg2.layout_name_combo, "rows")
    QTest.mouseClick(dlg2.export_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: dlg2.worker is None and dlg2.last_summary is not None, timeout=20000)
    assert dlg2.progress_bar.value() == 100
    x_evs = list(dlg2.progress_events)
    assert len(x_evs) >= 2
    assert x_evs[-1][0] == x_evs[-1][1]
    assert all(d < t for d, t in x_evs[:-1])
    pcts = [min(100, int(d * 100 / t)) for d, t in x_evs]
    assert pcts == sorted(pcts) and len(set(pcts)) >= 2

    dlg.close()
    dlg2.close()
    _pump(20)
    area.shutdown()


@pytest.mark.parametrize("locale", ["ru_RU", "en_US"])
def test_r5_user_max_gap_not_wiped_by_method_or_base_change(
    qtbot: QtBot, ui_ctx: UiContext, locale: str
) -> None:
    from protobench.application.export_layouts import (
        default_max_gap_for_samples,
        samples_from_plot_points,
    )

    src = _source(200)
    dlg = ExportDialog(ui_ctx, plot_source=src)
    dlg.setLocale(QLocale(locale))
    qtbot.addWidget(dlg)
    _select_data(dlg.layout_name_combo, "aligned")
    _select_data(dlg.method_combo, "auto")

    samples = {sid: samples_from_plot_points(pts) for sid, pts in src.series.items()}
    expected_default = default_max_gap_for_samples(samples, ["a", "b"], "a")
    fresh_gap = dlg.max_gap_spin.value()
    assert fresh_gap == pytest.approx(expected_default)

    # User types via keyboard into real spinbox widget.
    dlg.max_gap_spin.setFocus()
    dlg.max_gap_spin.selectAll()
    QTest.keyClicks(dlg.max_gap_spin, "7.5")
    QTest.keyClick(dlg.max_gap_spin, Qt.Key.Key_Return)
    assert dlg.max_gap_spin.value() == pytest.approx(7.5)

    _select_data(dlg.method_combo, "hold")
    assert dlg.max_gap_spin.value() == pytest.approx(7.5)
    _select_data(dlg.base_series_combo, "b")
    assert dlg.max_gap_spin.value() == pytest.approx(7.5)
    _select_data(dlg.method_combo, "linear")
    assert dlg.max_gap_spin.value() == pytest.approx(7.5)
    _select_data(dlg.method_combo, "auto")
    assert dlg.max_gap_spin.value() == pytest.approx(7.5)
    dlg.close()


def test_r6_image_completion_status_png_svg_pdf(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path
) -> None:
    area = _make_area(qtbot, ui_ctx, tmp_path, with_plot=True)
    dlg = area.export_dialog(initial_segment="image", modal=False)
    for fmt in ("png", "svg", "pdf"):
        _select_data(dlg.image_format_combo, fmt)
        target = tmp_path / f"render_out.{fmt}"
        dlg.target_path_override = target
        dlg.last_error = ""
        dlg.last_summary = None
        QTest.mouseClick(dlg.export_button, Qt.MouseButton.LeftButton)
        assert dlg.last_error == "", dlg.last_error
        assert target.is_file()
        assert dlg.last_summary is not None and dlg.last_summary.format == fmt
        text = dlg.status_label.text()
        assert text == ui_ctx.t("plots.export_done_image", path=str(target))
        assert "Exported rows" not in text and "rows: 0" not in text
        assert ui_ctx.t("plots.export_done_summary", rows=0, dropped=0) != text
    dlg.close()
    _pump(20)
    area.shutdown()


def test_r7_no_canvas_empty_plot_refused_and_run_source_still_works(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path
) -> None:
    area = _make_area(qtbot, ui_ctx, tmp_path)
    assert area.canvases == ()
    dlg = area.open_export_dialog()
    _select_data(dlg.data_format_combo, "csv")
    _select_data(dlg.layout_name_combo, "rows")
    expected_err = ui_ctx.t("plots.export_failed_summary", error=ui_ctx.t("plots.no_plots_reason"))
    for fmt, layout, name in (
        ("csv", "rows", "nc_c_rows"),
        ("xlsx", "rows", "nc_x_rows"),
        ("xlsx", "aligned", "nc_x_al"),
    ):
        _select_data(dlg.data_format_combo, fmt)
        _select_data(dlg.layout_name_combo, layout)
        t = tmp_path / name
        dlg.target_path_override = t
        dlg.last_error = ""
        dlg.last_summary = None
        QTest.mouseClick(dlg.export_button, Qt.MouseButton.LeftButton)
        assert dlg.worker is None and not dlg._job_active
        assert dlg.last_error == expected_err
        assert ui_ctx.t("plots.no_plots_reason") in dlg.status_label.text()
        suffix = ".csv" if fmt == "csv" else ".xlsx"
        assert not t.with_name(t.name + suffix).exists() and not t.exists()

    # Public plot export refuses empty plot sources cleanly.
    from protobench.application.export_xlsx import export_plot_data

    for layout in ("rows", "aligned", "long"):
        with pytest.raises(ValueError):
            export_plot_data(
                tmp_path / f"pub_empty_{layout}.csv",
                PlotSeriesSource(series={}, title="empty"),
                format="csv",
                options=ExportOptions(layout=layout),
            )
        assert not (tmp_path / f"pub_empty_{layout}.csv").exists()

    # Run-journal source export works even with canvases == ().
    run_dir = build_run(tmp_path / "data_root", "run_nocanvas")
    rdlg = area.export_dialog(
        preset="run",
        run_dir=run_dir,
        data_root=tmp_path / "data_root",
        modal=False,
    )
    _select_data(rdlg.data_format_combo, "csv")
    _select_data(rdlg.layout_name_combo, "rows")
    r_target = tmp_path / "run_ext" / "chosen"
    rdlg.target_path_override = r_target
    QTest.mouseClick(rdlg.export_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: rdlg.worker is None and rdlg.last_summary is not None, timeout=15000)
    assert rdlg.last_error == "", rdlg.last_error
    assert (tmp_path / "run_ext" / "chosen.csv").is_file()
    assert (tmp_path / "run_ext" / "run.json").is_file()

    # PlotsArea.export_data delegates run CSV sidecar, XLSX suffix and R10 containment.
    hc = area.export_data(tmp_path / "helper_csv", format="csv", run_dir=run_dir)
    assert hc.paths[0] == tmp_path / "helper_csv.csv" and (tmp_path / "run.json").is_file()
    hx = area.export_data(tmp_path / "helper_x", format="xlsx", run_dir=run_dir)
    assert hx.paths[0] == tmp_path / "helper_x.xlsx"
    with pytest.raises(ValueError):
        area.export_data(
            (tmp_path / "data_root") / "root_bad.xlsx",
            format="xlsx",
            run_dir=run_dir,
        )
    assert not ((tmp_path / "data_root") / "root_bad.xlsx").exists()
    with pytest.raises(ValueError):
        area.export_data(
            (tmp_path / "data_root") / "plot_root_bad.csv",
            format="csv",
            data_root=tmp_path / "data_root",
        )
    assert not ((tmp_path / "data_root") / "plot_root_bad.csv").exists()
    rdlg.close()
    dlg.close()
    _pump(20)
    area.shutdown()


def _slow_atomic_job(
    target: Any,
    _source: Any,
    *,
    format: str = "csv",
    options: Any = None,
    progress: Any = None,
    cancel_check: Any = None,
    **_extra: Any,
) -> ExportSummary:
    # Ignores cancel for ~6.5 s during simulated slow I/O chunks, then stages real CSV and commits.
    deadline = time.monotonic() + 6.5
    while time.monotonic() < deadline:
        time.sleep(0.05)

    def rows() -> Any:
        for i in range(10):
            yield (i, float(i))

    return write_csv_rows(
        target,
        ("row", "val"),
        rows(),
        progress=progress,
        cancel_check=cancel_check,
        total_hint=10,
    )


def test_r9_close_and_reject_nonblocking_no_late_overwrite_clean_tracking(
    qtbot: QtBot,
    ui_ctx: UiContext,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(dlg_mod, "export_plot_data", _slow_atomic_job)
    area = _make_area(qtbot, ui_ctx, tmp_path)
    src = _source(20)

    dlg_close = area.export_dialog(plot_source=src, initial_segment="data", modal=False)
    dlg_reject = area.export_dialog(plot_source=src, initial_segment="data", modal=False)
    target_a = tmp_path / "keep_a.csv"
    target_b = tmp_path / "keep_b.csv"
    target_a.write_bytes(b"SENTINEL-A")
    target_b.write_bytes(b"SENTINEL-B")
    dlg_close.target_path_override = target_a
    dlg_reject.target_path_override = target_b
    _select_data(dlg_close.data_format_combo, "csv")
    _select_data(dlg_reject.data_format_combo, "csv")

    QTest.mouseClick(dlg_close.export_button, Qt.MouseButton.LeftButton)
    QTest.mouseClick(dlg_reject.export_button, Qt.MouseButton.LeftButton)
    _pump(80)
    w_a = dlg_close.worker
    w_b = dlg_reject.worker
    assert w_a is not None and w_b is not None and w_a.isRunning() and w_b.isRunning()
    assert w_a in area._active_export_threads and w_b in area._active_export_threads

    t0 = time.monotonic()
    dlg_close.close()
    close_block_ms = (time.monotonic() - t0) * 1000.0

    t1 = time.monotonic()
    dlg_reject.reject()
    reject_block_ms = (time.monotonic() - t1) * 1000.0

    assert close_block_ms < 200.0, close_block_ms
    assert reject_block_ms < 200.0, reject_block_ms
    assert w_a.is_cancel_requested() and w_b.is_cancel_requested()
    _pump(20)
    # Worker refs still held in area active set until real thread finished.
    assert w_a in area._active_export_threads and w_b in area._active_export_threads

    # GUI heartbeat continues ticking after close.
    ticks: list[int] = []
    timer = QTimer(area)
    timer.timeout.connect(lambda: ticks.append(1))
    timer.start(15)
    _pump(250)
    timer.stop()
    assert len(ticks) >= 5
    assert w_a.isRunning() and w_b.isRunning()  # 6.5s job still running

    # Keep wrapper Python attrs accessible while waiting for real completion.
    workers_list = dlg_close._workers
    qtbot.waitUntil(
        lambda: (
            (not shiboken6.isValid(w_a) or not w_a.isRunning())
            and (not shiboken6.isValid(w_b) or not w_b.isRunning())
        ),
        timeout=12000,
    )
    _pump(150)
    assert len(area._active_export_threads) == 0
    assert len(workers_list) == 0 and len(dlg_reject._workers) == 0
    assert target_a.read_bytes() == b"SENTINEL-A"
    assert target_b.read_bytes() == b"SENTINEL-B"
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    area.shutdown()

    # Cancel (not close) on open dialog: late success slot must not report Exported rows.
    area2 = _make_area(qtbot, ui_ctx, tmp_path / "second_area")
    dlg_c = area2.export_dialog(plot_source=src, initial_segment="data", modal=False)
    dlg_c.target_path_override = tmp_path / "keep_c.csv"
    (tmp_path / "keep_c.csv").write_bytes(b"SENTINEL-C")
    _select_data(dlg_c.data_format_combo, "csv")
    QTest.mouseClick(dlg_c.export_button, Qt.MouseButton.LeftButton)
    _pump(50)
    dlg_c.cancel_job_btn.click()
    qtbot.waitUntil(lambda: dlg_c.worker is None, timeout=12000)
    _pump(50)
    assert "Exported rows" not in dlg_c.status_label.text()
    assert (tmp_path / "keep_c.csv").read_bytes() == b"SENTINEL-C"
    assert area2._active_export_threads == set()
    dlg_c.close()
    area2.shutdown()


def test_r9_area_shutdown_covers_direct_dialog_workers(
    qtbot: QtBot, ui_ctx: UiContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dlg_mod, "export_plot_data", _slow_atomic_job)
    area = _make_area(qtbot, ui_ctx, tmp_path)
    # Direct-constructed child dialog never appended to area._export_dialogs.
    dlg = ExportDialog(ui_ctx, plot_source=_source(10), parent=area, initial_segment="data")
    dlg.show()
    target = tmp_path / "direct_keep.csv"
    target.write_bytes(b"DIRECT-SENTINEL")
    dlg.target_path_override = target
    _select_data(dlg.data_format_combo, "csv")
    dlg.start_export()
    _pump(60)
    w = dlg.worker
    assert w is not None and w.isRunning() and dlg not in area._export_dialogs
    area.shutdown()
    qtbot.waitUntil(lambda: not shiboken6.isValid(w) or not w.isRunning(), timeout=12000)
    _pump(100)
    assert target.read_bytes() == b"DIRECT-SENTINEL"
    assert not shiboken6.isValid(w) or not w.isRunning()


def test_r9_ten_fresh_area_shutdown_subprocesses_exit_zero(tmp_path: Path) -> None:
    script = r"""
import os, sys, time
from pathlib import Path
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QEventLoop
from protobench.app import build
from protobench.application.export_common import ExportSummary
from protobench.application.export_layouts import PlotSeriesSource, write_csv_rows
from protobench.presentation.areas.plots import PlotsArea
from protobench.presentation.plots import export_dialog as dlg_mod

def slow_job(target, _source, *, format="csv", options=None, progress=None, cancel_check=None):
    def gen():
        for i in range(120):
            time.sleep(0.02)
            yield (i, float(i))
    return write_csv_rows(
        target, ("a", "b"), gen(), progress=progress,
        cancel_check=cancel_check, total_hint=120,
    )

app = QApplication(sys.argv)
out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
ctx = build(app, out / "s.ini")
area = PlotsArea(ctx, on_not_implemented=None)
area.show()
src = PlotSeriesSource(series={"s": ((0.0, 1.0),)}, title="p")
dlg = area.export_dialog(plot_source=src, initial_segment="data", modal=False)
dlg.target_path_override = out / "target.csv"
dlg.start_export()
deadline = time.monotonic() + 0.06
while time.monotonic() < deadline:
    app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 10)
    time.sleep(0.005)
t0 = time.monotonic()
area.shutdown()
block_ms = (time.monotonic() - t0) * 1000.0
end = time.monotonic() + 0.2
while time.monotonic() < end:
    app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 10)
    time.sleep(0.01)
info = {"block_ms": round(block_ms, 2), "active": len(area._active_export_threads)}
print("SHUT_JSON=" + __import__("json").dumps(info), flush=True)
sys.stdout.flush()
sys.stderr.flush()
raise SystemExit(0)
"""
    rcs: list[int] = []
    details: list[dict[str, Any]] = []
    for i in range(10):
        p = subprocess.run(
            [sys.executable, "-c", script, str(tmp_path / f"sub_{i}")],
            cwd=str(Path(__file__).resolve().parents[2]),
            capture_output=True,
            text=True,
            timeout=40,
            env={k: v for k, v in os.environ.items() if k != "TMPDIR"},
        )
        rcs.append(p.returncode)
        line = next((ln for ln in p.stdout.splitlines() if ln.startswith("SHUT_JSON=")), None)
        details.append(json.loads(line[len("SHUT_JSON=") :]) if line else {"err": p.stderr[-300:]})
        assert "QThread: Destroyed" not in p.stderr, p.stderr[-500:]
        assert "Internal C++ object" not in p.stderr, p.stderr[-500:]
    assert rcs == [0] * 10, (rcs, details)
    assert all(d.get("block_ms", 9999) < 2000 for d in details), details
