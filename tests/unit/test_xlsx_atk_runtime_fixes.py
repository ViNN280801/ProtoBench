"""Runtime regressions for ATK-xlsx-export-3 exit codes and ATK-4 snapshot offload."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

import openpyxl  # type: ignore[import-untyped]
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
import pytest
from support import source_pythonpath

from protobench.domain.plot_settings import CurveSettings, PlotSettings
from protobench.presentation.areas.plots import PlotsArea
from protobench.presentation.context import UiContext

_SRC_ROOT = Path(__file__).resolve().parents[2] / "src"


def _run_exit_child(body: str, tmp_path: Path) -> tuple[int, float, str, str]:
    # Match the application-wide SwitchIntervalPolicy scope from app.py so busy-spin
    # worker threads cannot starve main-thread joins under CPython's 5 ms default.
    code = (
        "import sys, time, atexit\n"
        "from protobench.application.transport.policy import SWITCH_INTERVAL_S\n"
        "sys.setswitchinterval(SWITCH_INTERVAL_S)\n"
        "from pathlib import Path\n"
        "from PySide6.QtCore import QCoreApplication\n"
        "marker = Path(sys.argv[1])\n"
        "def early_probe():\n"
        "    marker.write_text('ran', encoding='utf-8')\n"
        "atexit.register(early_probe)\n"
        "app = QCoreApplication([])\n"
        "from protobench.presentation.plots.export_render import ExportThread\n" + body
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = source_pythonpath()
    env["QT_QPA_PLATFORM"] = "offscreen"
    t0 = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "marker.txt")],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    wall = time.monotonic() - t0
    return proc.returncode, wall, proc.stdout, proc.stderr


def _exit_trigger(mode: str) -> str:
    if mode == "normal":
        return "pass\n"
    if mode.startswith("exit"):
        return f"sys.exit({int(mode[4:])})\n"
    return "raise RuntimeError('fatal failure from worker exit matrix')\n"


@pytest.mark.parametrize(
    ("kind", "n_threads", "mode", "expected_rc"),
    [
        ("cooperative", 1, "normal", 0),
        ("cooperative", 1, "exit7", 7),
        ("sleep5", 1, "normal", 0),
        ("sleep25", 1, "normal", 0),
        ("sleep25", 1, "exit7", 7),
        ("sleep5", 1, "exit3", 3),
        ("sleep25", 1, "raise", 1),
        ("sleep25", 6, "normal", 0),
        ("mixed", 6, "exit7", 7),
        ("mixed", 4, "exit3", 3),
    ],
)
def test_exit_status_matrix_with_stubborn_and_cooperative_workers(
    kind: str, n_threads: int, mode: str, expected_rc: int, tmp_path: Path
) -> None:
    if kind == "cooperative":
        job_def = (
            "def job(prog, cancel):\n"
            "    while not cancel():\n"
            "        time.sleep(0.01)\n"
            "    return None\n"
        )
    elif kind in ("sleep5", "sleep25"):
        secs = 5.0 if kind == "sleep5" else 25.0
        job_def = f"def job(prog, cancel):\n    time.sleep({secs})\n    return None\n"
    else:
        job_def = (
            "def job(prog, cancel, idx=0):\n"
            "    if idx % 2 == 0:\n"
            "        deadline = time.monotonic() + 20.0\n"
            "        while time.monotonic() < deadline:\n"
            "            pass\n"
            "    else:\n"
            "        time.sleep(25.0)\n"
            "    return None\n"
        )
    body = (
        job_def
        + "workers = []\n"
        + f"for i in range({n_threads}):\n"
        + "    w = ExportThread(lambda p, c, idx=i: job(p, c, idx))\n"
        + "    w.start()\n"
        + "    workers.append(w)\n"
        + "for w in workers:\n"
        + "    w.wait(100)\n"
        + "time.sleep(0.05)\n"
        + "print('THREADS_READY', flush=True)\n"
        + _exit_trigger(mode)
    )
    rc, wall, stdout, stderr = _run_exit_child(body, tmp_path)
    assert "THREADS_READY" in stdout, f"workers not started: stdout={stdout!r} stderr={stderr!r}"
    assert rc == expected_rc, f"expected rc={expected_rc}, got rc={rc} stderr={stderr[-400:]}"
    assert "QThread: Destroyed" not in stderr
    assert wall < 5.5, f"exit wall {wall:.3f}s >= 5.5s"
    assert (tmp_path / "marker.txt").exists(), "normal Python atexit teardown did not complete"


@pytest.mark.parametrize("mode", ["normal", "exit7", "exit3"])
def test_exit_status_without_export_threads_unaffected(mode: str, tmp_path: Path) -> None:
    rc, wall, _out, stderr = _run_exit_child(_exit_trigger(mode), tmp_path)
    assert "QThread: Destroyed" not in stderr
    expected = 0 if mode == "normal" else int(mode[4:])
    assert rc == expected
    assert wall < 3.5
    assert (tmp_path / "marker.txt").exists()


def _pump_until(app: QApplication, predicate: Any, timeout_s: float) -> bool:
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.002)
    app.processEvents()
    return bool(predicate())


def test_collect_plot_export_data_full_buffers_and_no_double_copy(
    qapp: QApplication, ui_ctx: UiContext
) -> None:
    curves = tuple(
        CurveSettings(id=f"c{i}", title=f"T{i}", field=f"f{i}", unit=f"u{i}") for i in range(3)
    )
    model = PlotSettings(curves=curves, max_points=5_000)
    area = PlotsArea(ui_ctx)
    canvas = area.add_plot_widget(model)
    assert canvas is not None
    ctrl = canvas.series
    for i, curve in enumerate(curves):
        pts = [(k * 0.25, float(i * 100 + k)) for k in range(3_000 - i * 400)]
        assert ctrl.ingest_values(curve.id, pts) == len(pts)
    extra = CurveSettings(id="extra_only", title="Extra", field="extra_f")
    ctrl.add_series(extra)
    ctrl.ingest_values("extra_only", [(1.0, 2.0), (3.0, 4.0)])

    source = area.collect_plot_export_data()
    expected_order = [c.id for c in curves] + ["extra_only"]
    assert tuple(source.series) == tuple(expected_order)
    assert tuple(source.series_order) == tuple(expected_order)
    assert source.ordered_ids() == expected_order
    for sid in expected_order:
        expected = ctrl.points(sid)
        assert source.series[sid] == expected
        assert len(source.series[sid]) == len(expected)
    area.shutdown()
    area.close()
    area.deleteLater()


_SNAPSHOT_OFFLOAD_SCRIPT = """
import json, os, sys, threading, time
from pathlib import Path
from PySide6.QtCore import QElapsedTimer, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from protobench.app import build
from protobench.domain.plot_settings import CurveSettings, PlotSettings
from protobench.presentation.areas.plots import PlotsArea

out_dir = Path(sys.argv[1])
out_dir.mkdir(parents=True, exist_ok=True)
csv_target = Path(sys.argv[2])
json_out = Path(sys.argv[3])
app = QApplication(sys.argv[:1])
ctx = build(app, out_dir / "cfg.ini")
n_points = 200_000
curves = tuple(CurveSettings(id=f"s{i}", title=f"s{i}", field=f"s{i}") for i in range(16))
area = PlotsArea(ctx)
area.resize(900, 640)
canvas = area.add_plot_widget(PlotSettings(curves=curves, max_points=n_points))
area.show()
ctrl = canvas.series
for i, curve in enumerate(curves):
    for chunk in range(5):
        lo = chunk * 40_000
        pts = [((lo + k) * 0.001, float(i) + (lo + k) * 0.5) for k in range(40_000)]
        ctrl.ingest_values(curve.id, pts)
app.processEvents()

dlg = area.export_dialog(preset="plot", modal=False)
dlg.set_segment("data")
idx = dlg.data_format_combo.findData("csv")
assert idx >= 0
dlg.data_format_combo.setCurrentIndex(idx)
dlg.target_path_override = csv_target
app.processEvents()

main_ident = threading.get_ident()
collect_threads = []
orig_collect = area.collect_plot_export_data
def spy_collect(*a, **kw):
    collect_threads.append(threading.get_ident())
    return orig_collect(*a, **kw)
area.collect_plot_export_data = spy_collect

import psutil
process = psutil.Process()

def rss_mib():
    return process.memory_info().rss / (1024.0 * 1024.0)

gaps = []
peak_rss = []
timer = QTimer()
timer.setInterval(10)
def on_tick():
    now = time.perf_counter()
    gaps.append((now - last[0]) * 1000.0)
    last[0] = now
    peak_rss.append(rss_mib())
timer.timeout.connect(on_tick)

import gc
# Finish the initial plot render before measuring the export click and event loop.
area.flush()
app.processEvents()
gc.collect()
app.processEvents()
rss_before = rss_mib()
last = [time.perf_counter()]
timer.start()
elapsed = QElapsedTimer()
elapsed.start()
QTest.mouseClick(dlg.export_button, Qt.MouseButton.LeftButton)
click_ms = float(elapsed.elapsed())
spin_end = time.perf_counter() + 0.35
while time.perf_counter() < spin_end:
    app.processEvents()
    time.sleep(0.002)
timer.stop()
gaps.append((time.perf_counter() - last[0]) * 1000.0)

max_gap = max(gaps)
rss_peak = max(peak_rss) if peak_rss else rss_before
result = {
    "click_ms": click_ms,
    "max_gap_ms": max_gap,
    "rss_before": rss_before,
    "rss_peak": rss_peak,
    "rss_delta_mib": rss_peak - rss_before,
    "collect_count": len(collect_threads),
    "all_collect_on_worker": bool(collect_threads)
    and all(t != main_ident for t in collect_threads),
    "last_error": dlg.last_error,
}
dlg.cancel_worker()
deadline = time.perf_counter() + 12.0
while time.perf_counter() < deadline and (
    dlg._job_active or (dlg.worker is not None and dlg.worker.isRunning())
):
    app.processEvents()
    time.sleep(0.01)
result["cancel_finished"] = not (
    dlg._job_active or (dlg.worker is not None and dlg.worker.isRunning())
)
result["last_error_after_cancel"] = dlg.last_error
json_out.write_text(json.dumps(result), encoding="utf-8")
dlg.cleanup()
dlg.close()
area.shutdown()
area.close()
app.processEvents()
sys.exit(0)
"""


def test_export_click_offloads_large_snapshot_off_gui_thread(tmp_path: Path) -> None:
    """Snapshot offloads to worker with responsive UI and bounded RSS delta (isolated child)."""
    csv_target = tmp_path / "offload_snapshot.csv"
    json_out = tmp_path / "result.json"
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            _SNAPSHOT_OFFLOAD_SCRIPT,
            str(tmp_path / "work"),
            str(csv_target),
            str(json_out),
        ],
        cwd=str(_SRC_ROOT.parent),
        env=dict(
            os.environ,
            PYTHONPATH=source_pythonpath(_SRC_ROOT.parent),
            QT_QPA_PLATFORM="offscreen",
        ),
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert done.returncode == 0, (
        f"snapshot probe child exited rc={done.returncode}: {done.stderr[-1500:]}"
    )
    res = json.loads(json_out.read_text(encoding="utf-8"))
    assert res["all_collect_on_worker"] and res["collect_count"] == 1, res
    assert res["last_error"] == "" and res["cancel_finished"], res
    assert res["click_ms"] < 100.0, f"GUI click blocked {res['click_ms']:.1f} ms: {res}"
    assert res["max_gap_ms"] < 200.0, (
        f"GUI heartbeat max gap {res['max_gap_ms']:.1f} ms (7.1 limit 200 ms): {res}"
    )
    assert res["rss_delta_mib"] < 384.0, (
        f"export RSS delta {res['rss_delta_mib']:.1f} MiB >= 384 MiB: {res}"
    )


def test_export_snapshot_once_consistent_under_concurrent_full_deque_ingest(
    qapp: QApplication, ui_ctx: UiContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    n_series, n_points = 4, 20_000
    curves = tuple(
        CurveSettings(id=f"s{i}", title=f"s{i}", field=f"s{i}", unit=f"u{i}")
        for i in range(n_series)
    )
    model = PlotSettings(curves=curves, max_points=n_points)
    area = PlotsArea(ui_ctx)
    area.resize(900, 640)
    canvas = area.add_plot_widget(model)
    assert canvas is not None
    area.show()
    dlg: Any = None
    timer = QTimer()
    try:
        ctrl = canvas.series
        for i, curve in enumerate(curves):
            pts = [(k * 0.001, float(i) + k * 0.25) for k in range(n_points)]
            assert ctrl.ingest_values(curve.id, pts) == n_points
        qapp.processEvents()

        ingested_batches = [0]
        ingest_clock = [100.0]

        def on_ingest_tick() -> None:
            ingest_clock[0] += 0.05
            t = ingest_clock[0]
            for i in range(n_series):
                ctrl.ingest_values(f"s{i}", [(t + i * 1e-4, float(i) + t)])
            ingested_batches[0] += 1

        timer.timeout.connect(on_ingest_tick)
        timer.setInterval(2)

        dlg = area.export_dialog(preset="plot", modal=False)
        dlg.set_segment("data")
        xlsx_idx = dlg.data_format_combo.findData("xlsx")
        assert xlsx_idx >= 0
        dlg.data_format_combo.setCurrentIndex(xlsx_idx)
        long_idx = dlg.layout_name_combo.findData("long")
        assert long_idx >= 0
        dlg.layout_name_combo.setCurrentIndex(long_idx)
        target = tmp_path / "concurrent_snapshot.xlsx"
        dlg.target_path_override = target

        captured: list[Any] = []
        orig_collect = area.collect_plot_export_data

        def spy_collect(*args: Any, **kwargs: Any) -> Any:
            snap = orig_collect(*args, **kwargs)
            captured.append(snap)
            return snap

        monkeypatch.setattr(area, "collect_plot_export_data", spy_collect)

        timer.start()
        t_start = time.perf_counter()
        try:
            QTest.mouseClick(dlg.export_button, Qt.MouseButton.LeftButton)
            ok = _pump_until(
                qapp,
                lambda: dlg.last_summary is not None or bool(dlg.last_error),
                20.0,
            )
        finally:
            timer.stop()
        elapsed = time.perf_counter() - t_start

        assert ok and dlg.last_error == "", f"export failed: {dlg.last_error!r}"
        assert dlg.last_summary is not None
        assert len(captured) == 1, f"expected exactly one snapshot, got {len(captured)}"
        assert ingested_batches[0] > 5, (
            f"concurrent ingestion barely ran ({ingested_batches[0]} ticks in {elapsed:.3f}s)"
        )
        snap = captured[0]
        expected_ids = [c.id for c in curves]
        assert snap.ordered_ids() == expected_ids
        for sid in expected_ids:
            assert len(snap.series[sid]) <= n_points
            assert len(ctrl.points(sid)) == n_points

        wb = openpyxl.load_workbook(str(target), read_only=True, data_only=True)
        data_ws = wb[wb.sheetnames[0]]
        rows = list(data_ws.iter_rows(values_only=True))
        meta_ws = wb["meta"]
        meta = {
            str(r[0]): r[1]
            for r in meta_ws.iter_rows(min_row=2, values_only=True)
            if r and r[0] is not None
        }
        wb.close()

        expected_points = [
            (float(t), sid, float(val)) for sid in snap.ordered_ids() for t, val in snap.series[sid]
        ]

        def _num(v: object) -> float:
            assert isinstance(v, (int, float)) and not isinstance(v, bool), type(v)
            return float(v)

        got_points = [(_num(r[0]), str(r[1]), _num(r[2])) for r in rows[1:]]
        assert got_points == expected_points
        assert len(rows[1:]) == dlg.last_summary.rows_written
        assert _num(meta["count_rows"]) == len(rows[1:])
        assert _num(meta["count_samples"]) == sum(len(pts) for pts in snap.series.values())
    finally:
        timer.stop()
        if dlg is not None:
            dlg.cleanup()
            dlg.close()
            dlg.deleteLater()
        area.shutdown()
        area.close()
        area.deleteLater()
        qapp.processEvents()


def test_xlsx_export_meta_module_uses_expected_format() -> None:
    # Guard that long-layout column order above matches the production generator.
    from protobench.application.export_layouts import (
        LONG_HEADER,
        PlotSeriesSource,
        iter_plot_long_cells,
    )

    src = PlotSeriesSource(series={"s": ((1.5, 2.5),)}, units={"s": "u"}, roles={"s": "r"})
    rows = list(iter_plot_long_cells(src, ["s"]))
    assert len(LONG_HEADER) == len(rows[0])
    assert rows[0][0] == 1.5 and rows[0][1] == "s" and rows[0][2] == 2.5
