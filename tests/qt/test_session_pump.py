"""Qt delivery adapter under a flooding producer: responsive GUI and no lost values."""

from __future__ import annotations

import threading

from PySide6.QtCore import QTimer
from pytestqt.qtbot import QtBot

from protobench.application.transport.delivery import DeliveryLane
from protobench.application.transport.session import ChannelSession, EventKind
from protobench.domain.transport import (
    ChannelState,
    ControlOp,
    RecordedValue,
    Rx,
    SendRequest,
    StateChanged,
)
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.presentation.connection.session_pump import QtSessionPump


class IdleWorker:
    def __init__(self, delivery: object) -> None:
        self.delivery = delivery
        self.alive = False

    def start(self) -> None:
        self.alive = True

    def submit(self, request: SendRequest) -> None:
        del request

    def cancel(self, tx_id: int) -> None:
        del tx_id

    def control(self, op: ControlOp) -> None:
        del op

    def reconnect(self) -> None:
        return

    def set_reconnect_enabled(self, enabled: bool) -> None:
        del enabled

    def close(self) -> None:
        self.alive = False

    def is_alive(self) -> bool:
        return self.alive


def test_flooding_fake_preserves_every_frame_and_gui_timer_latency(qtbot: QtBot) -> None:
    clock = PerfCounterClock()
    session = ChannelSession("flood", lambda delivery: IdleWorker(delivery), clock)
    pump = QtSessionPump(session, clock)
    session.open()
    session.drain_control()
    received: list[object] = []
    session.subscribe(frozenset({EventKind.RX, EventKind.RECORDED_VALUE}), received.append)
    bulk_wakes: list[DeliveryLane] = []
    pump.work_ready.connect(
        lambda lane: bulk_wakes.append(lane) if lane is DeliveryLane.BULK else None
    )
    heartbeat_gaps: list[int] = []
    previous = [clock.monotonic_ns()]
    heartbeat = QTimer(pump)
    heartbeat.setInterval(5)
    heartbeat.timeout.connect(lambda: _record_heartbeat(clock, previous, heartbeat_gaps))
    heartbeat.start()
    count = 4000

    def flood() -> None:
        session.delivery.put(StateChanged(ChannelState.OPEN))
        for index in range(count):
            session.delivery.put(Rx(index, bytes([index % 256])))
            session.delivery.put(RecordedValue(index, "series", float(index)))

    started = clock.monotonic_ns()
    producer = threading.Thread(target=flood, daemon=True)
    producer.start()
    qtbot.waitUntil(lambda: len(received) == count * 2, timeout=3000)
    producer.join(1.0)
    pump.drain_now()
    heartbeat.stop()
    elapsed_ms = (clock.monotonic_ns() - started) / 1_000_000

    assert len(received) == count * 2
    assert [event.t_ns for event in received if isinstance(event, Rx)] == list(range(count))
    assert len(bulk_wakes) <= 4
    assert heartbeat_gaps and max(heartbeat_gaps) < 500_000_000
    assert elapsed_ms < 3000
    pump.shutdown()


def _record_heartbeat(clock: PerfCounterClock, previous: list[int], gaps: list[int]) -> None:
    now = clock.monotonic_ns()
    gaps.append(now - previous[0])
    previous[0] = now


class ManualClock:
    def __init__(self) -> None:
        self.now = 0

    def monotonic_ns(self) -> int:
        return self.now


class NoEventStuckWorker(IdleWorker):
    def close(self) -> None:
        return


def test_close_timer_starts_without_delivery_and_stuck_can_recover(qtbot: QtBot) -> None:
    clock = ManualClock()
    worker = NoEventStuckWorker(None)
    session = ChannelSession("stuck", lambda _delivery: worker, clock)
    pump = QtSessionPump(session, clock)
    session.open()
    session.drain_control()
    assert not pump._close_timer.isActive()

    session.close()

    assert pump._close_timer.isActive()
    clock.now = 2_000_000_000
    qtbot.waitUntil(lambda: session.state is ChannelState.STUCK, timeout=1000)
    assert not pump._close_timer.isActive()

    worker.alive = False
    session.open()
    assert session.state is ChannelState.OPENING
    pump.shutdown()


def test_stale_bulk_timer_cannot_bypass_period_or_poll_when_idle(qtbot: QtBot) -> None:
    from protobench.application.transport.delivery import BULK_PERIOD_NS

    clock = ManualClock()
    session = ChannelSession("paced", IdleWorker, clock)
    pump = QtSessionPump(session, clock)
    received: list[object] = []
    session.subscribe(frozenset({EventKind.RX}), received.append)
    session.open()
    try:
        session.delivery.put(StateChanged(ChannelState.OPEN))
        session.delivery.put(Rx(0, b"first"))
        clock.now = BULK_PERIOD_NS - 1
        session.delivery.put(Rx(clock.now, b"second"))
        assert pump._bulk_timer.isActive()
        # A control notification can drain bulk before its queued timeout fires.
        clock.now += 1
        pump.work_ready.emit(DeliveryLane.CONTROL)
        assert len(received) == 2
        clock.now += 1
        session.delivery.put(Rx(clock.now, b"third"))
        pump._bulk_timer.stop()
        pump._on_bulk_timer()
        assert len(received) == 2
        assert pump._bulk_timer.isActive()
        clock.now = 2 * BULK_PERIOD_NS
        pump._bulk_timer.stop()
        pump._on_bulk_timer()
        assert len(received) == 3
        assert not pump._bulk_timer.isActive()
        pump._on_bulk_timer()
        assert not pump._bulk_timer.isActive()
    finally:
        pump.shutdown()
