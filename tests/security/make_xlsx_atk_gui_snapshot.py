"""Input builder and GUI-thread click probe for ATK-xlsx-export-4 snapshot stall."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import time

from PySide6.QtCore import QElapsedTimer, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from protobench.domain.plot_settings import CurveSettings, PlotSettings
from protobench.presentation.areas.plots import PlotsArea
from protobench.presentation.context import UiContext


@dataclass(frozen=True, slots=True)
class SnapshotClickTiming:
    click_ms: float
    hb_gap_ms: float
    last_error: str
    worker_finished: bool


def measure_plot_export_click_snapshot(
    ctx: UiContext,
    work_dir: Path,
    *,
    n_curves: int = 16,
    n_points: int = 500_000,
    max_points: int = 500_000,
) -> SnapshotClickTiming:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    work_dir.mkdir(parents=True, exist_ok=True)
    curves = tuple(CurveSettings(id=f"s{i}", title=f"s{i}", field=f"s{i}") for i in range(n_curves))
    model = PlotSettings(curves=curves, max_points=max_points)
    area = PlotsArea(ctx)
    area.resize(900, 640)
    canvas = area.add_plot_widget(model)
    assert canvas is not None
    area.show()
    try:
        ctrl = canvas.series
        for i, curve in enumerate(curves):
            pts = [(k * 0.001, float(i) + k * 0.5) for k in range(n_points)]
            appended = ctrl.ingest_values(curve.id, pts)
            assert appended == n_points, (curve.id, appended, n_points)
        app.processEvents()

        dlg = area.export_dialog(preset="plot", modal=False)
        dlg.set_segment("data")
        csv_idx = dlg.data_format_combo.findData("csv")
        assert csv_idx >= 0
        dlg.data_format_combo.setCurrentIndex(csv_idx)
        dlg.target_path_override = work_dir / "snapshot_probe.csv"
        app.processEvents()

        gaps: list[float] = []
        last = [time.perf_counter()]
        timer = QTimer()
        timer.setInterval(10)

        def on_tick() -> None:
            now = time.perf_counter()
            gaps.append((now - last[0]) * 1000.0)
            last[0] = now

        timer.timeout.connect(on_tick)
        timer.start()
        elapsed = QElapsedTimer()
        elapsed.start()
        try:
            btn: QWidget = dlg.export_button
            QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
            click_ms = float(elapsed.elapsed())
            spin_end = time.perf_counter() + 0.3
            while time.perf_counter() < spin_end:
                app.processEvents()
                time.sleep(0.002)
        finally:
            timer.stop()

        dlg.cancel_worker()
        wait_end = time.perf_counter() + 10.0
        while time.perf_counter() < wait_end and (
            dlg._job_active or (dlg.worker is not None and dlg.worker.isRunning())
        ):
            app.processEvents()
            time.sleep(0.005)
        worker_finished = not (
            dlg._job_active or (dlg.worker is not None and dlg.worker.isRunning())
        )
        max_gap = max(gaps) if gaps else 0.0
        timing = SnapshotClickTiming(
            click_ms=click_ms,
            hb_gap_ms=max_gap,
            last_error=dlg.last_error,
            worker_finished=worker_finished,
        )
        dlg.cleanup()
        dlg.close()
        dlg.deleteLater()
        app.processEvents()
        return timing
    finally:
        area.shutdown()
        area.close()
        area.deleteLater()
        app.processEvents()
