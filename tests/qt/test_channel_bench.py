"""Short real workloads check completeness, without wall-clock speed assertions."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from buildtools import channel_bench as channels

pytestmark = pytest.mark.qt


def test_nearest_rank_tail_in_ms() -> None:
    assert channels.p99_ms(list(range(100, 0, -1)) * 2) == 99 / 1e6
    assert channels.p99_ms([1234567]) == 1.234567
    with pytest.raises(ValueError):
        channels.p99_ms([])


@pytest.mark.parametrize("busy", [False, True])
def test_all_worker_wakes_reach_gui(qapp: QApplication, busy: bool) -> None:
    sample = channels.latency(busy=busy, count=5)
    assert sample["signals"] == 5
    assert sample["wake_p99_ms"] >= 0
    assert sample["signal_p99_ms"] >= 0
    assert bool(sample["busy_slices"]) == busy


def test_exchange_displays_entire_stream(qapp: QApplication, tmp_path: Path) -> None:
    sample = channels.serial(qapp, tmp_path, count=200)
    assert sample["frames"] == 200
    assert sample["bytes"] == 200_000
    assert sample["frames_s"] == pytest.approx(sample["mb_s"] * 1000)
    assert sample["batches"] >= 1
    assert sample["batch_p99_ms"] >= 0


def test_target_rate_records_gui_work(qapp: QApplication, tmp_path: Path) -> None:
    sample = channels.serial(qapp, tmp_path, count=100, paced=True)
    assert sample["frames"] == 100
    assert sample["timed_rows"] == 100
    assert sample["early_drains"] == 0
    assert sample["frame_p99_ms"] >= 0


def test_capture_measures_real_pcapng_and_limits(tmp_path: Path) -> None:
    result = channels.capture(tmp_path, count=20)
    assert result["confirmed"] == 20
    assert result["queue_bytes"] == 16 << 20
    assert result["segment_bytes"] == 64 << 20
    assert result["segments"] == 10
    assert result["peak_pending_records"] <= 20
    assert result["file_bytes"] == sum(p.stat().st_size for p in tmp_path.glob("*.pcapng"))
    assert result["file_bytes"] > 20000


def test_cadence_uses_actual_drain_times() -> None:
    result = channels.cadence([0, 1000000, 35000000, 68000000])
    assert result["min_interval_ms"] == 1
    assert result["early_drains"] == 2
    assert result["drains_s"] == pytest.approx(3 / 0.068)
    assert channels.cadence([4])["drains_s"] == 0


def test_timeout_exits_local_loop(qapp: QApplication) -> None:
    from PySide6.QtCore import QEventLoop

    with pytest.raises(TimeoutError):
        channels._run(QEventLoop(), timeout_ms=1)


def test_callback_failures_abort_measurement(qapp: QApplication) -> None:
    from PySide6.QtCore import QEventLoop, QTimer

    def fail() -> None:
        raise ValueError("callback failed")

    QTimer.singleShot(0, fail)
    with pytest.raises(ValueError, match="callback failed"):
        channels._run(QEventLoop(), timeout_ms=1000)


def test_only_measured_dock_disables_autonomous_collection(
    qapp: QApplication, tmp_path: Path
) -> None:
    from protobench.application.exchange import Exchange
    from protobench.app import build
    from protobench.presentation.areas.exchange_dock import ExchangeDock
    from protobench.domain.transport import Rx

    ctx = build(qapp, tmp_path / "dock.ini")
    normal = ExchangeDock(ctx)
    controlled = channels.MeasuredDock(ctx)
    log = Exchange("bench")
    for dock in (normal, controlled):
        dock.bind({"bench": log}, {"bench": "bench"}, "bench")
    try:
        assert normal._timer.isActive()
        assert not controlled._timer.isActive()
        log.post(Rx(0, b"hello"))
        normal._timer.timeout.emit()
        assert len(normal.table.rows) == 1
        assert not controlled.table.rows
    finally:
        normal.deleteLater()
        controlled.deleteLater()


def test_no_vacuous_gui_measurements() -> None:
    for changes in (dict(timed_rows=3999), dict(early_drains=1), dict(nonempty_updates=99)):
        sample: dict[str, float] = dict(timed_rows=4000, early_drains=0, nonempty_updates=115)
        sample.update(changes)
        with pytest.raises(RuntimeError):
            channels.validate_target(sample)


def test_default_latency_and_streams_stay_outside_the_scheduled_wait(
    monkeypatch: pytest.MonkeyPatch, qapp: QApplication, tmp_path: Path
) -> None:
    from collections.abc import Generator
    from contextlib import contextmanager

    calls: list[tuple[bool, bool]] = []
    active = False

    @contextmanager
    def wait() -> Generator[None]:
        nonlocal active
        active = True
        try:
            yield
        finally:
            active = False

    def latency(*, busy: bool) -> dict[str, float]:
        calls.append((busy, active))
        return {"busy_slices": float(busy)}

    def stream(app: QApplication, scratch: Path, *, count: int) -> None:
        assert not active
        raise StopIteration("stop before the stream")

    monkeypatch.setattr(channels, "scheduled_wait", wait, raising=False)
    monkeypatch.setattr(channels, "latency", latency)
    monkeypatch.setattr(channels, "wait_diagnostics", dict)
    monkeypatch.setattr(channels, "serial", stream)
    with pytest.raises(StopIteration, match="stop before the stream"):
        channels.measure(qapp, tmp_path)
    assert calls == [(True, False), (False, True), (True, True)]
