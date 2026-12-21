"""The generic blocking worker: I/O affinity, scheduling, matching, close and reconnect."""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable

from protobench.application.transport.delivery import SessionDelivery
from protobench.domain.transport import (
    ChannelError,
    ChannelState,
    Chunk,
    ControlKind,
    ControlOp,
    ErrorKey,
    LateResponse,
    SendRequest,
    StateChanged,
    TransactionDone,
    TransactionSent,
    TxStatus,
)
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.infrastructure.transports.worker import ChannelWorker, ReconnectPolicy


class FakeBackend:
    def __init__(self) -> None:
        self.opened = threading.Event()
        self.closed = threading.Event()
        self.cancel_calls = 0
        self.thread_ids: list[int] = []
        self.read_calls = 0
        self.read_results: list[Chunk | None] = []
        self.incoming: queue.Queue[Chunk | None] = queue.Queue()
        self.writes: list[bytes] = []
        self.write_times: list[int] = []
        self.write_timeouts: list[float] = []
        self.write_block_s = 0.0
        self.write_error: Exception | None = None
        self.read_error: Exception | None = None
        self.controls: list[ControlOp] = []
        self.clock = PerfCounterClock()

    def open(self) -> None:
        self.thread_ids.append(threading.get_ident())
        self.opened.set()

    def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
        del max_bytes
        self.thread_ids.append(threading.get_ident())
        self.read_calls += 1
        if self.read_error is not None:
            error, self.read_error = self.read_error, None
            raise error
        try:
            result = self.incoming.get(timeout=timeout_s)
            self.read_results.append(result)
            return result
        except queue.Empty:
            return None

    def write(self, data: bytes, timeout_s: float) -> int:
        self.write_timeouts.append(timeout_s)
        self.thread_ids.append(threading.get_ident())
        self.write_times.append(self.clock.monotonic_ns())
        if self.write_block_s:
            time.sleep(self.write_block_s)
        if self.write_error is not None:
            raise self.write_error
        self.writes.append(bytes(data))
        return len(data)

    def control(self, op: ControlOp) -> None:
        self.controls.append(op)

    def cancel(self) -> None:
        self.cancel_calls += 1
        self.incoming.put(None)

    def close(self) -> None:
        self.thread_ids.append(threading.get_ident())
        self.closed.set()


class StuckBackend(FakeBackend):
    def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
        del max_bytes, timeout_s
        threading.Event().wait()
        return None


def drain(delivery: SessionDelivery, events: list[object]) -> None:
    events.extend(delivery.drain_control())
    events.extend(delivery.drain_bulk(0, force=True))


def wait_for(
    delivery: SessionDelivery, events: list[object], predicate: Callable[[], bool]
) -> None:
    deadline = time.perf_counter() + 2.0
    while time.perf_counter() < deadline:
        drain(delivery, events)
        if predicate():
            return
        time.sleep(0.001)
    drain(delivery, events)
    assert predicate(), events


def make_worker(
    backend: FakeBackend,
    *,
    reconnect: ReconnectPolicy | None = None,
) -> tuple[ChannelWorker, SessionDelivery, list[object]]:
    events: list[object] = []
    delivery = SessionDelivery(lambda _lane: None)
    worker = ChannelWorker(
        lambda: backend,
        delivery,
        PerfCounterClock(),
        read_quantum_s=0.005,
        reconnect=reconnect or ReconnectPolicy(),
    )
    return worker, delivery, events


def test_all_backend_io_runs_on_one_non_caller_thread() -> None:
    backend = FakeBackend()
    worker, delivery, events = make_worker(backend)
    caller = threading.get_ident()
    worker.start()
    wait_for(delivery, events, backend.opened.is_set)
    worker.submit(SendRequest(1, b"abc"))
    worker.control(ControlOp(ControlKind.DTR, True))
    wait_for(delivery, events, lambda: bool(backend.writes))
    worker.close()
    worker.join(1.0)

    assert backend.thread_ids
    assert set(backend.thread_ids) != {caller}
    assert len(set(backend.thread_ids)) == 1
    assert backend.controls == [ControlOp(ControlKind.DTR, True)]
    assert any(
        isinstance(event, StateChanged) and event.state is ChannelState.OPEN for event in events
    )


def test_at_ns_waits_without_reads_or_busy_waiting_and_stamps_before_write() -> None:
    backend = FakeBackend()
    worker, delivery, events = make_worker(backend)
    worker.start()
    wait_for(delivery, events, backend.opened.is_set)
    clock = PerfCounterClock()
    at_ns = clock.monotonic_ns() + 30_000_000

    worker.submit(SendRequest(1, b"timed", at_ns=at_ns))
    reads_before_wait = backend.read_calls
    time.sleep(0.010)
    assert backend.writes == [] and backend.read_calls == reads_before_wait
    wait_for(delivery, events, lambda: bool(backend.writes))

    sent = next(event for event in events if isinstance(event, TransactionSent))
    assert at_ns <= sent.sent_at_ns <= backend.write_times[0]
    assert backend.write_times[0] >= at_ns
    worker.close()
    worker.join(1.0)


def test_timeout_budget_includes_write_and_each_retry_has_a_new_budget() -> None:
    backend = FakeBackend()
    backend.write_block_s = 0.030
    worker, delivery, events = make_worker(backend)
    worker.start()
    wait_for(delivery, events, backend.opened.is_set)

    worker.submit(SendRequest(9, b"request", expect_response=True, timeout_ms=40, retries=1))
    wait_for(
        delivery,
        events,
        lambda: any(
            isinstance(event, TransactionDone)
            and event.tx_id == 9
            and event.status is TxStatus.TIMEOUT
            for event in events
        ),
    )

    assert len(backend.writes) == 2
    sent = [event for event in events if isinstance(event, TransactionSent)]
    assert len(sent) == 2 and sent[1].sent_at_ns > sent[0].sent_at_ns
    done = next(event for event in events if isinstance(event, TransactionDone))
    assert done.sent_at_ns == sent[-1].sent_at_ns
    assert done.error is ErrorKey.TIMEOUT
    worker.close()
    worker.join(1.0)


def test_cancelled_matcher_consumes_late_reply_before_the_next_request() -> None:
    backend = FakeBackend()
    worker, delivery, events = make_worker(backend)
    worker.start()
    wait_for(delivery, events, backend.opened.is_set)
    worker.submit(SendRequest(1, b"first", expect_response=True, timeout_ms=500))
    wait_for(delivery, events, lambda: bool(backend.writes))

    worker.cancel(1)
    wait_for(
        delivery,
        events,
        lambda: any(
            isinstance(event, TransactionDone) and event.status is TxStatus.CANCELLED
            for event in events
        ),
    )
    worker.submit(SendRequest(2, b"second", expect_response=True, timeout_ms=500))
    backend.incoming.put(Chunk(b"late"))
    wait_for(delivery, events, lambda: any(isinstance(event, LateResponse) for event in events))
    backend.incoming.put(Chunk(b"fresh"))
    wait_for(
        delivery,
        events,
        lambda: any(
            isinstance(event, TransactionDone)
            and event.tx_id == 2
            and event.status is TxStatus.ANSWERED
            for event in events
        ),
    )

    done = [event for event in events if isinstance(event, TransactionDone)]
    assert done[-1].response == b"fresh"
    assert not any(event.tx_id == 2 and event.response == b"late" for event in done)
    worker.close()
    worker.join(1.0)


def test_close_cancels_read_and_is_nonblocking_even_when_backend_is_stuck() -> None:
    backend = StuckBackend()
    worker, delivery, events = make_worker(backend)
    worker.start()
    wait_for(delivery, events, backend.opened.is_set)

    started = time.perf_counter()
    worker.close()
    elapsed = time.perf_counter() - started

    assert elapsed < 0.1
    assert worker.is_alive()
    assert not worker.join(0.02)
    assert worker.daemon
    assert backend.cancel_calls >= 1


def test_unexpected_failure_does_not_reconnect_by_default() -> None:
    backend = FakeBackend()
    backend.read_error = OSError("cable pulled")
    created = 0

    def factory() -> FakeBackend:
        nonlocal created
        created += 1
        return backend

    events: list[object] = []
    delivery = SessionDelivery(lambda _lane: None)
    worker = ChannelWorker(factory, delivery, PerfCounterClock(), read_quantum_s=0.005)
    worker.start()
    wait_for(
        delivery,
        events,
        lambda: any(
            isinstance(event, StateChanged) and event.state is ChannelState.FAILED
            for event in events
        ),
    )
    worker.join(1.0)

    assert created == 1
    assert any(isinstance(event, ChannelError) for event in events)


def test_running_experiment_hook_enables_bounded_reconnect_without_resending() -> None:
    backends = [FakeBackend(), FakeBackend()]
    backends[0].read_error = OSError("cable pulled")
    created = 0

    def factory() -> FakeBackend:
        nonlocal created
        backend = backends[created]
        created += 1
        return backend

    events: list[object] = []
    delivery = SessionDelivery(lambda _lane: None)
    worker = ChannelWorker(
        factory,
        delivery,
        PerfCounterClock(),
        read_quantum_s=0.005,
        reconnect=ReconnectPolicy(initial_delay_ns=1_000_000, max_delay_ns=2_000_000),
    )
    worker.set_reconnect_enabled(True)
    worker.start()
    wait_for(delivery, events, lambda: created == 2 and backends[1].opened.is_set())
    worker.close()
    worker.join(1.0)

    states = [event.state for event in events if isinstance(event, StateChanged)]
    assert ChannelState.RECONNECTING in states
    assert states.count(ChannelState.OPEN) == 2
    assert backends[0].write_times == []


def test_backoff_is_capped_at_thirty_seconds() -> None:
    policy = ReconnectPolicy()
    delays = [policy.delay_ns(attempt) for attempt in range(1, 10)]
    assert delays[:3] == [500_000_000, 1_000_000_000, 2_000_000_000]
    assert delays[-1] == 30_000_000_000


def test_write_failure_completes_transaction_once() -> None:
    backend = FakeBackend()
    backend.write_error = OSError("write failed")
    worker, delivery, events = make_worker(backend)
    worker.start()
    wait_for(delivery, events, backend.opened.is_set)

    worker.submit(SendRequest(3, b"x", expect_response=True, timeout_ms=100))
    wait_for(
        delivery,
        events,
        lambda: any(isinstance(event, TransactionDone) for event in events),
    )
    worker.join(1.0)

    done = [event for event in events if isinstance(event, TransactionDone)]
    assert len(done) == 1
    assert done[0].status is TxStatus.ERROR and done[0].error is ErrorKey.WRITE_FAILED


def test_partial_chunks_share_the_frame_completion_timestamp() -> None:
    backend = FakeBackend()
    worker, delivery, events = make_worker(backend)
    worker.start()
    wait_for(delivery, events, backend.opened.is_set)
    worker.submit(SendRequest(4, b"request", expect_response=True, timeout_ms=500))
    wait_for(delivery, events, lambda: bool(backend.writes))

    backend.incoming.put(Chunk(b"a", frame_complete=False))
    time.sleep(0.005)
    backend.incoming.put(Chunk(b"b", frame_complete=True))
    wait_for(
        delivery,
        events,
        lambda: any(
            isinstance(event, TransactionDone) and event.status is TxStatus.ANSWERED
            for event in events
        ),
    )

    from protobench.domain.transport import Rx

    received = next(event for event in events if isinstance(event, Rx))
    done = next(event for event in events if isinstance(event, TransactionDone))
    assert received.data == b"ab"
    assert done.response == b"ab" and done.received_at_ns == received.t_ns
    worker.close()
    worker.join(1.0)


def test_reconnect_fails_active_request_and_never_resends_it() -> None:
    backends = [FakeBackend(), FakeBackend()]
    created = 0

    def factory() -> FakeBackend:
        nonlocal created
        backend = backends[created]
        created += 1
        return backend

    events: list[object] = []
    delivery = SessionDelivery(lambda _lane: None)
    worker = ChannelWorker(
        factory,
        delivery,
        PerfCounterClock(),
        read_quantum_s=0.005,
        reconnect=ReconnectPolicy(initial_delay_ns=1_000_000, max_delay_ns=2_000_000),
    )
    worker.set_reconnect_enabled(True)
    worker.start()
    wait_for(delivery, events, backends[0].opened.is_set)
    worker.submit(SendRequest(5, b"once", expect_response=True, timeout_ms=500))
    wait_for(delivery, events, lambda: bool(backends[0].writes))
    backends[0].read_error = OSError("gone")
    backends[0].incoming.put(None)

    wait_for(delivery, events, lambda: created == 2 and backends[1].opened.is_set())
    done = [event for event in events if isinstance(event, TransactionDone)]
    assert len(done) == 1
    assert done[0].status is TxStatus.ERROR and done[0].error is ErrorKey.DISCONNECTED
    assert backends[0].writes == [b"once"] and backends[1].writes == []
    worker.close()
    worker.join(1.0)


def test_line_states_are_polled_on_the_worker_and_emitted_only_on_change() -> None:
    from protobench.domain.transport import LineStates, LineStatesChanged

    class LineBackend(FakeBackend):
        def line_states(self) -> LineStates:
            self.thread_ids.append(threading.get_ident())
            return LineStates(cts=True, dsr=False, ri=True, cd=False)

    backend = LineBackend()
    worker, delivery, events = make_worker(backend)
    worker.start()
    wait_for(
        delivery,
        events,
        lambda: any(isinstance(event, LineStatesChanged) for event in events),
    )
    worker.close()
    worker.join(1.0)

    changed = [event for event in events if isinstance(event, LineStatesChanged)]
    assert changed == [LineStatesChanged(LineStates(cts=True, dsr=False, ri=True, cd=False))]


def test_disabling_experiment_hook_during_backoff_stops_reconnect() -> None:
    backend = FakeBackend()
    backend.read_error = OSError("gone")
    created = 0

    def factory() -> FakeBackend:
        nonlocal created
        created += 1
        return backend

    events: list[object] = []
    delivery = SessionDelivery(lambda _lane: None)
    worker = ChannelWorker(
        factory,
        delivery,
        PerfCounterClock(),
        read_quantum_s=0.005,
        reconnect=ReconnectPolicy(initial_delay_ns=50_000_000, max_delay_ns=50_000_000),
    )
    worker.set_reconnect_enabled(True)
    worker.start()
    wait_for(
        delivery,
        events,
        lambda: any(
            isinstance(event, StateChanged) and event.state is ChannelState.RECONNECTING
            for event in events
        ),
    )
    worker.set_reconnect_enabled(False)
    wait_for(
        delivery,
        events,
        lambda: any(
            isinstance(event, StateChanged) and event.state is ChannelState.FAILED
            for event in events
        ),
    )
    worker.join(1.0)
    assert created == 1


def test_submit_during_backoff_fails_disconnected_and_is_not_sent_later() -> None:
    backends = [FakeBackend(), FakeBackend()]
    backends[0].read_error = OSError("gone")
    created = 0

    def factory() -> FakeBackend:
        nonlocal created
        backend = backends[created]
        created += 1
        return backend

    events: list[object] = []
    delivery = SessionDelivery(lambda _lane: None)
    worker = ChannelWorker(
        factory,
        delivery,
        PerfCounterClock(),
        read_quantum_s=0.005,
        reconnect=ReconnectPolicy(initial_delay_ns=20_000_000, max_delay_ns=20_000_000),
    )
    worker.set_reconnect_enabled(True)
    worker.start()
    wait_for(
        delivery,
        events,
        lambda: any(
            isinstance(event, StateChanged) and event.state is ChannelState.RECONNECTING
            for event in events
        ),
    )
    worker.submit(SendRequest(44, b"do-not-resend", expect_response=True, timeout_ms=100))
    wait_for(
        delivery,
        events,
        lambda: any(
            isinstance(event, TransactionDone)
            and event.tx_id == 44
            and event.error is ErrorKey.DISCONNECTED
            for event in events
        ),
    )
    wait_for(delivery, events, lambda: created == 2 and backends[1].opened.is_set())
    worker.close()
    worker.join(1.0)
    assert backends[1].writes == []


def test_partial_writes_use_the_remaining_budget_not_a_fresh_timeout() -> None:
    from unit.test_channel_session import FakeClock

    from protobench.domain.transport import Frame, Rx

    clock = FakeClock()

    class PartialBackend(FakeBackend):
        def write(self, data: bytes, timeout_s: float) -> int:
            self.write_timeouts.append(timeout_s)
            self.writes.append(data[:1])
            clock.now += 2_000_000
            if len(self.writes) == 3:
                self.incoming.put(Chunk(b"ok"))
            return 1

    backend = PartialBackend()
    events: list[object] = []
    delivery = SessionDelivery(lambda _lane: None)
    worker = ChannelWorker(lambda: backend, delivery, clock, read_quantum_s=0.005)
    worker.start()
    try:
        wait_for(delivery, events, backend.opened.is_set)
        worker.submit(SendRequest(55, b"abc", expect_response=True, timeout_ms=50))
        wait_for(delivery, events, lambda: any(isinstance(e, TransactionDone) for e in events))

        assert backend.writes == [b"a", b"b", b"c"]
        assert backend.write_timeouts == [0.050, 0.048, 0.046]
        (done,) = [e for e in events if isinstance(e, TransactionDone)]
        assert done == TransactionDone(
            55, TxStatus.ANSWERED, sent_at_ns=0, received_at_ns=6_000_000, response=b"ok"
        )
        assert [e for e in events if isinstance(e, Rx)] == [Rx(6_000_000, b"ok", matched_tx_id=55)]
        assert [e for e in events if isinstance(e, Frame)] == [
            Frame(6_000_000, b"ok", matched_tx_id=55)
        ]
    finally:
        worker.close()
        assert worker.join(1.0)


def test_reconnect_discards_incomplete_bytes_from_the_previous_backend() -> None:
    from protobench.domain.transport import Rx

    backends = [FakeBackend(), FakeBackend()]
    created = 0

    def factory() -> FakeBackend:
        nonlocal created
        backend = backends[created]
        created += 1
        return backend

    events: list[object] = []
    delivery = SessionDelivery(lambda _lane: None)
    worker = ChannelWorker(factory, delivery, PerfCounterClock(), read_quantum_s=0.005)
    worker.start()
    wait_for(delivery, events, backends[0].opened.is_set)
    backends[0].incoming.put(Chunk(b"stale-", frame_complete=False))
    wait_for(delivery, events, lambda: bool(backends[0].read_results))

    worker.reconnect()
    wait_for(delivery, events, backends[1].opened.is_set)
    backends[1].incoming.put(Chunk(b"fresh", frame_complete=True))
    wait_for(delivery, events, lambda: any(isinstance(event, Rx) for event in events))
    worker.close()
    worker.join(1.0)

    received = [event.data for event in events if isinstance(event, Rx)]
    assert received == [b"fresh"]
