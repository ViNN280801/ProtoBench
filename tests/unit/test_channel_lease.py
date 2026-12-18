"""A67/D4/D5 lease ownership, manual gate and FIFO cancellation."""

from __future__ import annotations

import pytest

from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.session import ChannelSession, SessionStateError
from protobench.domain.transport import (
    ChannelState,
    ControlOp,
    SendRequest,
    StateChanged,
    TransactionDone,
    TxStatus,
)
from protobench.infrastructure.transports.clock import PerfCounterClock


class LeaseWorker:
    def __init__(self) -> None:
        self.delivery: SessionDelivery | None = None
        self.requests: list[SendRequest] = []
        self.cancelled: list[int] = []
        self.alive = False

    def start(self) -> None:
        assert self.delivery is not None
        self.alive = True
        self.delivery.put(StateChanged(ChannelState.OPEN))

    def submit(self, request: SendRequest) -> None:
        self.requests.append(request)

    def cancel(self, tx_id: int) -> None:
        self.cancelled.append(tx_id)
        assert self.delivery is not None
        self.delivery.put(TransactionDone(tx_id, TxStatus.CANCELLED))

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


def make_session() -> tuple[ChannelSession, LeaseWorker]:
    worker = LeaseWorker()

    def factory(delivery: SessionDelivery) -> LeaseWorker:
        worker.delivery = delivery
        return worker

    session = ChannelSession("lease", factory, PerfCounterClock())
    session.open()
    session.drain_control()
    return session, worker


def test_single_owner_and_release() -> None:
    session, _worker = make_session()
    lease = session.acquire("manual")

    with pytest.raises(SessionStateError) as found:
        session.acquire("other")
    assert found.value.message_key == "channel.error.session_busy"

    lease.release()
    other = session.acquire("other")
    assert other.owner == "other" and not other.released


def test_cancel_all_preserves_fifo_and_finishes_on_gui_drain() -> None:
    session, worker = make_session()
    lease = session.acquire("manual")
    first = session.send_raw(lease, b"first")
    second = session.send_raw(lease, b"second")
    completed: list[int] = []
    first.on_done(lambda tx: completed.append(tx.tx_id))
    second.on_done(lambda tx: completed.append(tx.tx_id))

    lease.cancel_all()

    assert worker.cancelled == [first.tx_id, second.tx_id]
    assert completed == []
    session.drain_control()
    assert completed == [first.tx_id, second.tx_id]


def test_manual_gate_blocks_send_without_losing_values() -> None:
    session, worker = make_session()
    lease = session.acquire("manual")
    lease.set_manual_gate(False)

    with pytest.raises(SessionStateError) as found:
        session.send_raw(lease, b"held")
    assert found.value.message_key == "channel.error.manual_gate_closed"
    assert worker.requests == []

    lease.set_manual_gate(True)
    tx = session.send_raw(lease, b"allowed")
    assert worker.requests[0].data == b"allowed" and tx.status is TxStatus.QUEUED


def test_lease_survives_reconnect_but_a_released_lease_cannot_send() -> None:
    session, worker = make_session()
    lease = session.acquire("experiment")

    session.reconnect()
    assert worker.delivery is not None
    worker.delivery.put(StateChanged(ChannelState.OPEN))
    session.drain_control()
    tx = session.send_raw(lease, b"after-reconnect")
    assert tx.session_id == "lease"

    lease.release()
    with pytest.raises(SessionStateError) as found:
        session.send_raw(lease, b"late")
    assert found.value.message_key == "channel.error.lease_released"
