"""Measure virtual serial reception through Qt, queued signal latency and capture."""

from __future__ import annotations

import gc
import json
import queue
import statistics
import sys
import tempfile
import threading
import time
from types import TracebackType
from pathlib import Path

from PySide6.QtCore import QEvent, QEventLoop, QObject, Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import QApplication

from protobench.app import build
from protobench.application.exchange import Capture, Exchange, Record
from protobench.application.transport.policy import SwitchIntervalPolicy
from protobench.infrastructure.capture import Writer
from protobench.infrastructure.qt_guard import install_pickle_guard, use_private_qt_folder
from protobench.application.transport.delivery import BULK_PERIOD_NS, SessionDelivery
from protobench.application.transport.session import ChannelSession, EventKind
from protobench.domain.devices import ChannelKind
from protobench.domain.transport import BulkEvent, Chunk, ControlOp, Frame, Rx
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.infrastructure.transports.timing import scheduled_wait
from protobench.infrastructure.transports.worker import ChannelWorker
from protobench.presentation.areas.exchange_dock import ExchangeDock
from protobench.presentation.connection.session_pump import QtSessionPump
from protobench.presentation.context import UiContext

now = PerfCounterClock().monotonic_ns
PAYLOAD = bytes(range(250)) * 4


def p99_ms(values: list[int]) -> float:
    """Nearest-rank p99, converting nanoseconds once after sorting."""
    if not values:
        raise ValueError("missing samples")
    return sorted(values)[(99 * len(values) - 1) // 100] / 1e6


def cadence(starts: list[int]) -> dict[str, float]:
    """Use nonempty bulk drains only. Exclude session startup and shutdown."""
    gaps = [b - a for a, b in zip(starts[:-1], starts[1:], strict=True)]
    return dict(
        min_interval_ms=min(gaps, default=0) / 1e6,
        early_drains=sum(gap < BULK_PERIOD_NS for gap in gaps),
        drains_s=len(gaps) * 1e9 / sum(gaps) if sum(gaps) else 0,
    )


def _run(loop: QEventLoop, timeout_ms: int = 30000) -> None:
    failures: list[BaseException] = []

    def fail(
        kind: type[BaseException], exc: BaseException, traceback: TracebackType | None
    ) -> None:
        failures.append(exc)
        loop.quit()

    previous = sys.excepthook
    watchdog = QTimer()
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(loop.quit)
    watchdog.start(timeout_ms)
    sys.excepthook = fail
    try:
        loop.exec()
    finally:
        sys.excepthook = previous
    if failures:
        raise failures[0]
    if not watchdog.isActive():
        raise TimeoutError("channel benchmark timed out")
    watchdog.stop()


class _Probe(QObject):
    sent = Signal(object)

    def __init__(self, count: int) -> None:
        super().__init__()
        self.loop = QEventLoop()
        self.count = count
        self.wakes: list[int] = []
        self.signals: list[int] = []
        self.slices = 0
        self.sent.connect(self.receive, Qt.ConnectionType.QueuedConnection)

    def send(self) -> None:
        for _ in range(self.count):
            deadline = now() + 5_000_000
            time.sleep(0.005)
            stamp = now()
            self.wakes.append(stamp - deadline)
            self.sent.emit(stamp)

    @Slot(object)
    def receive(self, stamp: int) -> None:
        self.signals.append(now() - stamp)
        if len(self.signals) == self.count:
            self.loop.quit()

    def busy(self) -> None:
        until = now() + 2_000_000
        while now() < until:
            pass
        self.slices += 1


def latency(*, busy: bool, count: int = 300) -> dict[str, float]:
    """Time a 5 ms sleep and delivery to the GUI separately, idle or in 2 ms slices."""
    probe = _Probe(count)
    timer = QTimer()
    if busy:
        timer.timeout.connect(probe.busy)
        timer.start(0)
    worker = threading.Thread(target=probe.send, daemon=True)
    worker.start()
    try:
        _run(probe.loop)
    finally:
        timer.stop()
        worker.join(2)
    if worker.is_alive() or len(probe.signals) != count or busy and not probe.slices:
        raise RuntimeError("incomplete signal probe")
    return dict(
        signals=count,
        busy_slices=probe.slices,
        wake_p99_ms=p99_ms(probe.wakes),
        signal_p99_ms=p99_ms(probe.signals),
    )


class _SerialSource:
    """Replace only the blocking device port with fixed-size complete reads."""

    def __init__(self, count: int, paced: bool) -> None:
        self.paced = paced
        self.deadline = now()
        self.remaining = count
        self.cancelled = threading.Event()

    def open(self) -> None:
        pass

    def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
        if self.remaining:
            if self.paced:
                self.deadline += 1_000_000
                _pace(self.deadline)
            self.remaining -= 1
            return Chunk(PAYLOAD[:max_bytes])
        self.cancelled.wait(timeout_s)
        return None

    def cancel(self) -> None:
        self.cancelled.set()

    def close(self) -> None:
        self.cancel()

    def write(self, data: bytes, timeout_s: float) -> int:
        raise NotImplementedError

    def control(self, op: ControlOp) -> None:
        raise NotImplementedError


def _pace(deadline: int) -> None:
    remaining = deadline - now()
    if remaining > 0:
        time.sleep(remaining / 1e9)


class MeasuredDock(ExchangeDock):
    """Give the pump sole ownership of table updates for the controlled workload."""

    def __init__(self, ctx: UiContext) -> None:
        super().__init__(ctx)
        self._timer.stop()


TARGET_FRAMES = 4000


def validate_target(sample: dict[str, float]) -> None:
    """Require a full p99 population and no autonomous or premature updates."""
    if (
        sample["early_drains"]
        or sample["timed_rows"] != TARGET_FRAMES
        or sample["nonempty_updates"] < 100
    ):
        raise RuntimeError(f"invalid GUI batch workload: {sample}")


def serial(
    app: QApplication, scratch: Path, count: int = 12000, *, paced: bool = False
) -> dict[str, float]:
    """Include control delivery, 30 Hz bulk drains, table refresh and synchronous painting."""
    clock = PerfCounterClock()
    loop = QEventLoop()
    log = Exchange("bench")
    log.configure(ChannelKind.SERIAL, False)
    dock = MeasuredDock(build(app, scratch / "bench.ini"))
    dock.bind({"bench": log}, {"bench": "bench"}, "bench")
    dock.show()
    app.processEvents()
    batches: list[int] = []
    starts: list[int] = []
    delays: list[int] = []
    received = 0
    timed_rows = 0
    updates = 0
    workers: list[ChannelWorker] = []

    def factory(delivery: SessionDelivery) -> ChannelWorker:
        worker = ChannelWorker(lambda: _SerialSource(count, paced), delivery, clock)
        workers.append(worker)
        return worker

    class MeasuredSession(ChannelSession):
        def drain_bulk(self, now_ns: int, *, force: bool = False) -> tuple[BulkEvent, ...]:
            nonlocal received, timed_rows, updates
            before = len(dock.table.rows)
            started = now()
            events = super().drain_bulk(now_ns, force=force)
            if events:
                starts.append(now_ns)
                dock.refresh()
                dock.view.viewport().repaint()
                duration = now() - started
                added = sum(r.direction == "rx" for r in dock.table.rows[before:])
                timed_rows += added
                if added:
                    updates += 1
                    batches.append(duration)
                received += sum(isinstance(event, Rx) for event in events)
                if received >= count and len(delays) >= count:
                    loop.quit()
            return events

    def frame(event: object) -> None:
        if isinstance(event, Frame):
            delays.append(now() - event.t_ns)
        if received >= count and len(delays) >= count:
            loop.quit()

    session = MeasuredSession("bench", factory, clock)
    session.delivery.observer = log.post
    session.subscribe(frozenset({EventKind.FRAME}), frame)
    pump = QtSessionPump(session, clock, dock)
    started = now()
    session.open()
    try:
        _run(loop)
        elapsed = (now() - started) / 1e9
        displayed = sum(r.direction == "rx" for r in dock.table.rows)
    finally:
        pump.shutdown()
        dock.close()
        dock.deleteLater()
        if not workers[0].join(2):
            raise TimeoutError("serial worker did not stop")
        QApplication.sendPostedEvents(dock, QEvent.Type.DeferredDelete)
    frames = len(delays)
    if (
        frames != count
        or received != count
        or timed_rows != count
        or displayed != count
        or log.stats.errors
        or log.stats.rx_bytes != count * len(PAYLOAD)
    ):
        raise RuntimeError("incomplete serial stream")
    return dict(
        **cadence(starts),
        frame_p99_ms=p99_ms(delays),
        frames=frames,
        bytes=log.stats.rx_bytes,
        frames_s=frames / elapsed,
        mb_s=log.stats.rx_bytes / 1e6 / elapsed,
        batches=len(starts),
        timed_rows=timed_rows,
        nonempty_updates=updates,
        batch_p99_ms=p99_ms(batches),
    )


def capture(folder: Path, count: int = 1000) -> dict[str, float]:
    """Measure a paced UDP write and flush. Pending includes any in-flight record."""
    options = Capture(str(folder), "bench", "pcapng", channel=ChannelKind.UDP)
    writer = Writer(options)
    peak = 0
    started = now()
    try:
        for seq in range(1, count + 1):
            _pace(started + seq * 1_000_000)
            writer.offer(
                Record(
                    "bench",
                    seq,
                    now(),
                    time.time_ns(),
                    ChannelKind.UDP,
                    "rx",
                    PAYLOAD,
                    "127.0.0.1:1234",
                    "127.0.0.1:5678",
                )
            )
            peak = max(peak, seq - writer.progress.confirmed)
    finally:
        writer.stop()
        stopped = writer.wait(5)
    elapsed = (now() - started) / 1e9
    progress = writer.progress
    if not stopped or progress.state != "done" or progress.confirmed != count:
        raise RuntimeError(f"incomplete UDP capture: {progress}")
    return dict(
        confirmed=progress.confirmed,
        queue_bytes=options.queue_bytes,
        segment_bytes=options.segment_bytes,
        segments=options.segments,
        peak_pending_records=peak,
        frames_s=count / elapsed,
        file_bytes=sum(p.stat().st_size for p in folder.glob("*.pcapng")),
    )


def wait_diagnostics() -> dict[str, float]:
    """Expose coarse Windows timeout rounding and perf_counter resolution on the host."""
    event = threading.Event()
    commands: queue.Queue[int] = queue.Queue()
    events: list[int] = []
    gets: list[int] = []
    for _ in range(100):
        stamp = now()
        event.wait(0.005)
        events.append(now() - stamp)
        stamp = now()
        try:
            commands.get(timeout=0.005)
        except queue.Empty:
            gets.append(now() - stamp)
    return dict(
        event_wait_p99_ms=p99_ms(events),
        queue_get_p99_ms=p99_ms(gets),
        resolution_ns=time.get_clock_info("perf_counter").resolution * 1e9,
    )


def measure(app: QApplication, scratch: Path) -> dict[str, float]:
    results = wait_diagnostics()
    results["default_switch_ms"] = sys.getswitchinterval() * 1000
    results.update({"default_" + k: v for k, v in latency(busy=True).items()})
    with SwitchIntervalPolicy().scoped():
        results["switch_ms"] = sys.getswitchinterval() * 1000
        with scheduled_wait():
            for prefix, busy in (("idle_", False), ("busy_", True)):
                sample = latency(busy=busy)
                results.update({prefix + k: v for k, v in sample.items() if k != "busy_slices"})
                if busy:
                    results["busy_slices"] = sample["busy_slices"]
        serial(app, scratch, count=500)
        runs: list[dict[str, float]] = []
        for _ in range(5):
            gc.collect()  # Finalize the previous Qt fixture on its owning thread.
            runs.append(serial(app, scratch))
        results.update({k: statistics.median(r[k] for r in runs) for k in runs[0]})
        results["min_frames_s"] = min(r["frames_s"] for r in runs)
        results["max_frames_s"] = max(r["frames_s"] for r in runs)
        gc.collect()
        target = serial(app, scratch, count=TARGET_FRAMES, paced=True)
        validate_target(target)
        gc.collect()
        results.update({"target_" + k: v for k, v in target.items()})
        results["flood_batch_p99_ms"] = results.pop("batch_p99_ms")
        results["batch_p99_ms"] = results.pop("target_batch_p99_ms")
        results.update({"udp_" + k: v for k, v in capture(scratch).items()})
    return results


if __name__ == "__main__":
    install_pickle_guard()
    application = QApplication([])
    application.setQuitOnLastWindowClosed(False)
    with tempfile.TemporaryDirectory(prefix="channel-bench-") as directory:
        use_private_qt_folder(Path(directory) / "qt")
        print(json.dumps(measure(application, Path(directory)), allow_nan=False))
