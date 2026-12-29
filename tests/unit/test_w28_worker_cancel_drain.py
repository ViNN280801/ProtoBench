"""W28 R1: cancelled active worker transactions release the queue slot promptly."""

from __future__ import annotations

import threading
import time

import pytest
from unit.test_channel_worker import FakeBackend, drain, make_worker, wait_for
from unit.test_receive_worker import PLAN

from protobench.domain.transport import (
    Chunk,
    ErrorKey,
    LateResponse,
    SendRequest,
    TransactionDone,
    TxStatus,
)

pytestmark = pytest.mark.unit


def _done_for(events: list[object], tx_id: int) -> list[TransactionDone]:
    return [e for e in events if isinstance(e, TransactionDone) and e.tx_id == tx_id]


def test_cancelled_active_late_reply_frees_slot_for_next_tx() -> None:
    reading = threading.Event()

    class BlockingReadBackend(FakeBackend):
        def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
            if self.writes == [b"q1"] and not reading.is_set():
                reading.set()
                return self.incoming.get(timeout=1.0)
            return super().read(max_bytes, timeout_s)

    backend = BlockingReadBackend()
    worker, delivery, events = make_worker(backend)
    worker.start()
    try:
        wait_for(delivery, events, backend.opened.is_set)
        worker.submit(SendRequest(1, b"q1", expect_response=True, timeout_ms=1500, receive=PLAN))
        worker.submit(SendRequest(2, b"q2", expect_response=True, timeout_ms=1000, receive=PLAN))
        assert reading.wait(timeout=1.0)
        assert backend.writes == [b"q1"]

        t0 = time.perf_counter()
        worker.cancel(1)
        backend.incoming.put(Chunk(b"a!"))
        wait_for(
            delivery,
            events,
            lambda: any(isinstance(e, LateResponse) and e.tx_id == 1 for e in events),
        )
        deadline = time.perf_counter() + 0.5
        while time.perf_counter() < deadline and len(backend.writes) < 2:
            drain(delivery, events)
            time.sleep(0.001)
        drain(delivery, events)
        assert backend.writes[:2] == [b"q1", b"q2"]
        assert time.perf_counter() - t0 < 0.5

        backend.incoming.put(Chunk(b"a!"))
        wait_for(
            delivery,
            events,
            lambda: any(
                e.tx_id == 2 and e.status is TxStatus.ANSWERED for e in _done_for(events, 2)
            ),
        )
        done1 = _done_for(events, 1)
        assert len(done1) == 1
        assert done1[0].status is TxStatus.CANCELLED
        assert done1[0].error is ErrorKey.CANCELLED
        late = [e for e in events if isinstance(e, LateResponse) and e.tx_id == 1]
        assert len(late) == 1
        done2 = _done_for(events, 2)
        assert len(done2) == 1 and done2[0].status is TxStatus.ANSWERED
        assert done2[0].response == b"a!"
    finally:
        worker.close()
        worker.join(2.0)


def test_cancelled_silent_no_reply_drains_within_bounded_grace() -> None:
    backend = FakeBackend()
    worker, delivery, events = make_worker(backend)
    worker.start()
    try:
        wait_for(delivery, events, backend.opened.is_set)
        worker.submit(SendRequest(1, b"q1", expect_response=True, timeout_ms=1500, receive=PLAN))
        worker.submit(SendRequest(2, b"q2", expect_response=True, timeout_ms=1000, receive=PLAN))
        wait_for(delivery, events, lambda: len(backend.writes) >= 1)

        t0 = time.perf_counter()
        worker.cancel(1)
        deadline = time.perf_counter() + 0.8
        while time.perf_counter() < deadline and len(backend.writes) < 2:
            drain(delivery, events)
            time.sleep(0.001)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        drain(delivery, events)

        assert len(backend.writes) >= 2, events
        assert backend.writes[:2] == [b"q1", b"q2"]
        assert elapsed_ms < 400.0, f"cancelled silent tx held slot for {elapsed_ms:.1f} ms"

        backend.incoming.put(Chunk(b"a!"))
        wait_for(
            delivery,
            events,
            lambda: any(
                e.tx_id == 2 and e.status is TxStatus.ANSWERED for e in _done_for(events, 2)
            ),
        )
        done1 = _done_for(events, 1)
        assert len(done1) == 1
        assert done1[0].status is TxStatus.CANCELLED
        assert all(e.status is not TxStatus.TIMEOUT for e in done1)
        assert not [e for e in events if isinstance(e, LateResponse) and e.tx_id == 1]
    finally:
        worker.close()
        worker.join(2.0)
