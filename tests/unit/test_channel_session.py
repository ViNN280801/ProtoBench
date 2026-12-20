"""GUI-side channel session state and transaction delivery, with a fake worker."""

from __future__ import annotations

from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.session import ChannelSession, SessionStateError
from protobench.domain.transport import (
    ChannelState,
    ControlKind,
    ControlOp,
    ErrorKey,
    SendRequest,
    StateChanged,
    TransactionDone,
    TxStatus,
)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0

    def monotonic_ns(self) -> int:
        return self.now


class FakeWorker:
    def __init__(self) -> None:
        self.delivery: SessionDelivery | None = None
        self.requests: list[SendRequest] = []
        self.cancelled: list[int] = []
        self.controls: list[ControlOp] = []
        self.alive = False
        self.reconnect_enabled: list[bool] = []
        self.reconnect_calls = 0

    def start(self) -> None:
        assert self.delivery is not None
        self.alive = True
        self.delivery.put(StateChanged(ChannelState.OPEN))

    def submit(self, request: SendRequest) -> None:
        self.requests.append(request)

    def cancel(self, tx_id: int) -> None:
        self.cancelled.append(tx_id)

    def control(self, op: ControlOp) -> None:
        self.controls.append(op)

    def reconnect(self) -> None:
        self.reconnect_calls += 1

    def set_reconnect_enabled(self, enabled: bool) -> None:
        self.reconnect_enabled.append(enabled)

    def close(self) -> None:
        return

    def emit(self, event: object) -> None:
        assert self.delivery is not None
        self.delivery.put(event)  # type: ignore[arg-type]

    def is_alive(self) -> bool:
        return self.alive


def current_state(session: ChannelSession) -> ChannelState:
    return session.state


def make_session() -> tuple[ChannelSession, FakeWorker, FakeClock]:
    worker = FakeWorker()
    clock = FakeClock()
    session = ChannelSession("s1", lambda delivery: _attach(worker, delivery), clock)
    return session, worker, clock


def _attach(worker: FakeWorker, delivery: SessionDelivery) -> FakeWorker:
    worker.delivery = delivery
    return worker


def test_open_close_and_transaction_callbacks_run_when_events_are_drained() -> None:
    session, worker, _clock = make_session()
    session.open()
    session.drain_control()
    assert current_state(session) is ChannelState.OPEN

    lease = session.acquire("test")
    tx = session.send_raw(lease, b"abc")
    done: list[TxStatus] = []
    tx.on_done(lambda found: done.append(found.status))
    assert worker.requests[0].data == b"abc" and done == []
    worker.emit(TransactionDone(tx.tx_id, TxStatus.SENT, sent_at_ns=10))
    session.drain_control()
    assert tx.status is TxStatus.SENT and tx.sent_at_ns == 10 and done == [TxStatus.SENT]

    tx2 = session.send_raw(lease, b"next")
    tx2.cancel()
    assert worker.cancelled == [tx2.tx_id]
    session.control(ControlOp(ControlKind.RTS, False))
    assert worker.controls == [ControlOp(ControlKind.RTS, False)]
    session.close()
    assert current_state(session) is ChannelState.CLOSING
    worker.alive = False
    worker.emit(StateChanged(ChannelState.CLOSED))
    session.drain_control()
    assert current_state(session) is ChannelState.CLOSED


def test_stuck_close_is_reported_without_waiting_and_blocks_reopen_until_thread_ends() -> None:
    session, worker, clock = make_session()
    session.open()
    session.drain_control()
    session.close()

    clock.now = 1_999_999_999
    session.check_close_timeout()
    assert current_state(session) is ChannelState.CLOSING
    clock.now = 2_000_000_000
    session.check_close_timeout()
    assert current_state(session) is ChannelState.STUCK

    try:
        session.open()
    except SessionStateError as exc:
        assert exc.message_key == "channel.error.still_closing"
    else:
        raise AssertionError("open must be refused while the old worker is alive")
    worker.alive = False
    session.open()
    assert current_state(session) is ChannelState.OPENING


def test_manual_reconnect_and_experiment_hook_are_delegated() -> None:
    session, worker, _clock = make_session()
    session.open()
    session.drain_control()

    session.reconnect()
    assert worker.reconnect_calls == 1
    assert current_state(session) is ChannelState.RECONNECTING
    session.set_experiment_running(True)
    session.set_experiment_running(False)
    assert worker.reconnect_enabled == [False, True, False]


def test_disconnected_transaction_is_not_retried() -> None:
    session, worker, _clock = make_session()
    session.open()
    session.drain_control()
    lease = session.acquire("test")
    tx = session.send_raw(lease, b"abc")
    worker.emit(TransactionDone(tx.tx_id, TxStatus.ERROR, error=ErrorKey.DISCONNECTED))
    session.drain_control()

    assert tx.status is TxStatus.ERROR and tx.error is ErrorKey.DISCONNECTED
    assert len(worker.requests) == 1


def test_reopen_after_stuck_worker_drains_its_terminal_event_before_new_open() -> None:
    session, worker, clock = make_session()
    session.open()
    session.drain_control()
    session.close()
    clock.now = 2_000_000_000
    session.check_close_timeout()
    assert current_state(session) is ChannelState.STUCK

    worker.alive = False
    worker.emit(StateChanged(ChannelState.CLOSED))
    session.open()
    session.drain_control()

    assert current_state(session) is ChannelState.OPEN


def test_close_during_backoff_ignores_queued_reconnect_states() -> None:
    session, worker, _clock = make_session()
    session.set_experiment_running(True)
    session.open()
    session.drain_control()
    worker.emit(StateChanged(ChannelState.RECONNECTING))
    session.drain_control()
    # The worker finishes an attempt before the GUI processes the next delivery.
    worker.emit(StateChanged(ChannelState.OPEN))
    worker.emit(StateChanged(ChannelState.RECONNECTING))
    session.close()
    session.drain_control()
    assert current_state(session) is ChannelState.CLOSING
    worker.emit(StateChanged(ChannelState.CLOSED))
    session.drain_control()
    assert current_state(session) is ChannelState.CLOSED
