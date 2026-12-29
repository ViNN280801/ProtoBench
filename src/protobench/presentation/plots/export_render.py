"""Plot image export (PNG/SVG/PDF) and background export worker (W34, PS 7, UX69).

Heavy libraries are imported lazily only inside export functions called after user
action (never at import time or before ``MainWindow.first_painted``):
``lazy.pyqtgraph()`` first, then ``importlib.import_module("pyqtgraph.exporters")``.
PDF uses ``QPdfWriter`` from ``PySide6.QtGui`` directly (mockup PDF path, no modal
print dialog, no ``QtPrintSupport`` dependency so no CUPS plugin enters bundle).

Qt scene painting stays on the GUI thread. Large images use a QPicture for
off-thread encoding, then atomically replace the destination like small exports.
Image, CSV, XLSX and bundle exports run on ExportThread workers with
cooperative Cancel and progress signals. Worker threads are owned without a Qt
parent widget (``parent=None``) so closing or deleting a dialog can never destroy a
running ``QThread``. ``stop_threads`` cancels non-blockingly by default and joins only
when an explicit positive ``timeout_ms`` is passed (e.g. area shutdown).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
import atexit
import importlib
import shutil
import time
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QThread, Signal
import shiboken6

from protobench import lazy
from protobench.application.export_common import (
    ExportCancelledError,
    ExportSummary,
    IMAGE_FORMATS,
    AtomicFile,
)

from protobench.application.export_image import ImagePlan, PDF_DPI, SCREEN_DPI, Resources
from protobench.presentation.plots.export_snapshot import PlotSnapshot, plot_size

WHITE_HEX = "#ffffff"


def _bg_color(plot_item: Any, background: str) -> Any:
    if background != "screen":
        return WHITE_HEX
    try:
        views = plot_item.scene().views()
        if views:
            return views[0].backgroundBrush().color()
    except Exception:
        pass
    return WHITE_HEX


def _render_png(
    exporters: Any, plot_item: Any, tmp: Path, bg: Any, width: int | None, height: int | None
) -> None:
    ex = exporters.ImageExporter(plot_item)
    ex.params["background"] = bg
    ex.params["invertValue"] = False
    ex.params["antialias"] = True
    if width is not None and int(width) >= 16:
        ex.params["width"] = int(width)
    if height is not None and int(height) >= 16:
        ex.params["height"] = int(height)
    if int(ex.params["width"]) < 32:
        ex.params["width"] = 640
    if int(ex.params["height"]) < 32:
        ex.params["height"] = 480
    if not ImagePlan(SCREEN_DPI, (int(ex.params["width"]), int(ex.params["height"]))).fits:
        raise ValueError("invalid raster dimensions")
    ex.export(fileName=str(tmp))


def _render_svg(
    exporters: Any, plot_item: Any, tmp: Path, bg: Any, width: int | None, height: int | None
) -> None:
    ex = exporters.SVGExporter(plot_item)
    ex.params["background"] = bg
    if width is not None and int(width) >= 16:
        ex.params["width"] = float(width)
    if height is not None and int(height) >= 16:
        ex.params["height"] = float(height)
    if float(ex.params["width"]) < 32:
        ex.params["width"] = 640.0
    if float(ex.params["height"]) < 32:
        ex.params["height"] = 480.0
    # pyqtgraph emits only a viewBox. Add the same intrinsic dimensions so
    # browsers and print applications agree on the size at 100% zoom.
    svg: bytes = ex.export(toBytes=True)
    w, h = int(ex.params["width"]), int(ex.params["height"])
    if b"<svg " not in svg:
        raise RuntimeError("invalid SVG")
    tmp.write_bytes(svg.replace(b"<svg ", f'<svg width="{w}" height="{h}" '.encode(), 1))


def capture_plot(item: Any, plan: ImagePlan, background: str) -> PlotSnapshot:
    lazy.pyqtgraph()
    exporters = importlib.import_module("pyqtgraph.exporters")
    return PlotSnapshot.capture(exporters.ImageExporter(item), plan, _bg_color(item, background))


def render_plot_image(
    plot_item: Any,
    target: Path | str,
    *,
    image_format: str = "png",
    background: str = "print",
    width: int | None = None,
    height: int | None = None,
    dpi: int | None = None,
    protected: Iterable[Path | str] = (),
) -> ExportSummary:
    """Render one plot item to PNG, SVG or PDF atomically; print-white by default."""
    fmt = image_format.lower().lstrip(".")
    if fmt not in IMAGE_FORMATS:
        raise ValueError("unsupported image format")
    if background not in ("print", "screen"):
        raise ValueError("unsupported background mode")
    lazy.pyqtgraph()
    exporters = importlib.import_module("pyqtgraph.exporters")
    bg = _bg_color(plot_item, background)

    atomic = AtomicFile(
        target,
        protected=protected,
        suffix=f".{fmt}",
        expected_suffix=f".{fmt}",
    )
    with atomic as tmp:
        if fmt == "svg":
            _render_svg(exporters, plot_item, tmp, bg, width, height)
        elif fmt == "png" and dpi is None:
            _render_png(exporters, plot_item, tmp, bg, width, height)
        else:
            if fmt == "pdf":
                plan = ImagePlan(PDF_DPI if dpi is None else dpi)
            else:
                w, h = plot_size(plot_item)
                plan = ImagePlan.png(
                    width or w, height or h, dpi if dpi is not None else SCREEN_DPI
                )
            capture_plot(plot_item, plan, background).save(tmp)
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise RuntimeError("image export produced an empty file")
        atomic.commit()
    dest = atomic.target
    return ExportSummary(paths=(dest,), folder=dest.parent, format=fmt)


def available_memory() -> int | None:
    try:
        return int(lazy.psutil().virtual_memory().available)
    except Exception:
        return None


def sample_resources(folder: Path) -> Resources:
    """Worker only. Disk queries may block on mounted network volumes."""
    try:
        disk = shutil.disk_usage(folder).free
    except OSError:
        disk = None
    try:
        # A nonzero interval measures this sample even on a new worker thread.
        cpu = float(lazy.psutil().cpu_percent(interval=0.15))
    except Exception:
        cpu = None
    return Resources(available_memory(), disk, cpu)


def save_snapshot(
    snapshot: PlotSnapshot, target: Path, cancel: Callable[[], bool] | None = None
) -> ExportSummary:
    fmt = "png" if snapshot.plan.pixels is not None else "pdf"
    atomic = AtomicFile(target, suffix=f".{fmt}", expected_suffix=f".{fmt}", cancel_check=cancel)
    with atomic as tmp:
        snapshot.save(tmp)
        if not tmp.stat().st_size:
            raise RuntimeError("image export produced an empty file")
        atomic.commit()
    return ExportSummary(paths=(atomic.target,), folder=atomic.target.parent, format=fmt)


class ImageJob(QObject):
    """Sample resources, wait for GUI consent and a drawing, then encode it."""

    checked = Signal(object)

    def __init__(self, target: Path, plan: ImagePlan, points: int) -> None:
        super().__init__()
        self.target = target
        self.plan = plan
        self.points = points
        self.resources = Resources()
        self._ready = threading.Event()
        self._snapshot: PlotSnapshot | None = None
        self.error_key = ""

    def resolve(self, snapshot: PlotSnapshot | None = None, *, error_key: str = "") -> None:
        self._snapshot = snapshot
        self.error_key = error_key
        self._ready.set()

    def __call__(
        self, progress: Callable[[int, int], None], cancel: Callable[[], bool]
    ) -> ExportSummary:
        self.resources = sample_resources(self.target.parent)
        if cancel():
            raise ExportCancelledError()
        self.checked.emit(self)
        while not self._ready.wait(0.05):
            if cancel():
                raise ExportCancelledError()
        if self.error_key:
            raise RuntimeError(self.error_key)
        if cancel() or self._snapshot is None:
            raise ExportCancelledError()
        progress(1, 3)
        if self.plan.needs_confirmation(self.points):
            # A user can leave the warning open indefinitely.
            self.resources = sample_resources(self.target.parent)
            if self.plan.estimate(self.points, self.resources).blocked:
                self.error_key = "plots.export_resources_changed"
                raise RuntimeError(self.error_key)
        if cancel():
            raise ExportCancelledError()
        summary = save_snapshot(self._snapshot, self.target, cancel)
        progress(3, 3)
        return summary


JobFn = Callable[[Callable[[int, int], None], Callable[[], bool]], ExportSummary]


_LIVE_EXPORT_THREADS: set[ExportThread] = set()
_EXIT_JOIN_BUDGET_S = 1.0


def _join_live_threads_at_exit() -> None:
    """Cancel and join workers in one shared budget; keep live QThreads C++-owned."""
    live = [w for w in list(_LIVE_EXPORT_THREADS) if shiboken6.isValid(w) and w.isRunning()]
    for w in live:
        w.cancel()
    deadline = time.monotonic() + _EXIT_JOIN_BUDGET_S
    for w in live:
        if not w.isRunning():
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        w.wait(max(1, int(remaining * 1000)))
    still_running = [w for w in live if shiboken6.isValid(w) and w.isRunning()]
    if still_running:
        # C++ main QThread owns these wrappers, so module teardown never calls ~QThread
        # on a running thread; Python finalizes normally and keeps the real exit code.
        main_qthread = QThread.currentThread()
        for w in still_running:
            w.setParent(main_qthread)


class ExportThread(QThread):
    """Background worker thread for CSV/XLSX/bundle file exports."""

    progress_changed = Signal(int, int)
    succeeded = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, job: JobFn, parent: Any = None) -> None:
        super().__init__(parent)
        self._job = job
        self._cancel_event = threading.Event()
        self.finished.connect(self._on_self_finished)

    def start(self, priority: QThread.Priority = QThread.Priority.InheritPriority) -> None:
        _LIVE_EXPORT_THREADS.add(self)
        super().start(priority)

    def _on_self_finished(self) -> None:
        _LIVE_EXPORT_THREADS.discard(self)
        if shiboken6.isValid(self):
            self.deleteLater()

    def cancel(self) -> None:
        self._cancel_event.set()

    def is_cancel_requested(self) -> bool:
        return self._cancel_event.is_set()

    def run(self) -> None:
        def emit_progress(done: int, total: int) -> None:
            if shiboken6.isValid(self):
                self.progress_changed.emit(int(done), int(total))

        try:
            result = self._job(emit_progress, self._cancel_event.is_set)
        except ExportCancelledError:
            if shiboken6.isValid(self):
                self.cancelled.emit()
        except Exception as exc:
            if shiboken6.isValid(self):
                self.failed.emit(str(exc) or type(exc).__name__)
        else:
            if shiboken6.isValid(self):
                if self._cancel_event.is_set():
                    self.cancelled.emit()
                else:
                    self.succeeded.emit(result)


atexit.register(_join_live_threads_at_exit)


def stop_threads(workers: Iterable[ExportThread], timeout_ms: int = 0) -> None:
    """Cancel worker threads; join only when ``timeout_ms > 0`` (never blocks by default)."""
    live = list(workers)
    for w in live:
        if shiboken6.isValid(w) and w.isRunning():
            w.cancel()
    if timeout_ms <= 0:
        return
    for w in live:
        if shiboken6.isValid(w) and w.isRunning():
            w.wait(int(timeout_ms))
