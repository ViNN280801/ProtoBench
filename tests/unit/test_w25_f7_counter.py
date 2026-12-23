"""F7 counter staging/commit atomicity probe with deterministic 2-thread interleaving."""

from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any

from protobench.application import frame_engine
from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.session import ChannelSession
from protobench.domain.expr import StepCounter
from protobench.domain.resolve import resolver
from protobench.domain.transport import ChannelState, SendRequest, StateChanged


class _Clock:
    def monotonic_ns(self) -> int:
        return 0


class _Worker:
    def __init__(self) -> None:
        self.delivery: SessionDelivery | None = None
        self.requests: list[SendRequest] = []
        self.lock = threading.Lock()
        self.alive = False

    def start(self) -> None:
        self.alive = True
        assert self.delivery is not None
        self.delivery.put(StateChanged(ChannelState.OPEN))

    def submit(self, request: SendRequest) -> None:
        with self.lock:
            self.requests.append(request)

    def cancel(self, tx_id: int) -> None:
        return

    def control(self, op: object) -> None:
        return

    def close(self) -> None:
        self.alive = False

    def is_alive(self) -> bool:
        return self.alive

    def reconnect(self) -> None:
        return

    def set_reconnect_enabled(self, enabled: bool) -> None:
        return

    def set_inbound(self, plan: object) -> None:
        return


def test_f7_counter_stage_commit_atomic_under_barrier_forced_overlap(
    monkeypatch: Any,
) -> None:
    worker = _Worker()
    session = ChannelSession(
        "s-f7",
        lambda delivery: _attach_worker(worker, delivery),
        _Clock(),
    )
    session.open()
    session.drain_control()
    assert session.state is ChannelState.OPEN

    monkeypatch.setattr(resolver, "resolve", lambda *_a, **_k: SimpleNamespace(issues=()))

    class _Plan:
        settings = SimpleNamespace(timing=SimpleNamespace(response_timeout_ms=50, retries=0))
        await_response = False

    monkeypatch.setattr(frame_engine, "build_frame", lambda *_a, **_k: None)

    from protobench.domain.receive import ResponsePlan

    monkeypatch.setattr(ResponsePlan, "for_command", staticmethod(lambda *_a, **_k: _Plan()))

    # Deterministic barrier: thread A enters fake build_frame holding session counter lock,
    # signals main thread, and holds an event window while thread B attempts send_command.
    # A second probe forces two threads to stage simultaneously only if lock is absent.
    a_inside = threading.Event()
    release_a = threading.Event()
    entries = 0
    entries_lock = threading.Lock()
    max_concurrent_entries = 0

    class _Built:
        def __init__(self, wire: bytes, counter: StepCounter) -> None:
            self.issues: tuple[object, ...] = ()
            self.wire = wire
            self._counter = counter

        def commit_counter(self) -> None:
            self._counter.advance()

    def fake_build(_resolved: object, _params: object, ctx: Any) -> _Built:
        nonlocal entries, max_concurrent_entries
        counter = ctx.counter
        assert counter is not None
        with entries_lock:
            entries += 1
            max_concurrent_entries = max(max_concurrent_entries, entries)
        val = counter.peek()
        if threading.current_thread().name == "f7-A":
            a_inside.set()
            assert release_a.wait(timeout=2.0)
        with entries_lock:
            entries -= 1
        return _Built(bytes([val % 256]), counter)  # counter value encoded on wire

    monkeypatch.setattr(frame_engine, "build_frame", fake_build)

    lease = session.acquire("exp")
    proto = SimpleNamespace(commands=(SimpleNamespace(id="c", opens_request=True),))
    errors: list[BaseException] = []

    def run_one() -> None:
        try:
            session.send_command(lease, proto, "c")  # type: ignore[arg-type]
        except Exception as exc:
            errors.append(exc)

    t_a = threading.Thread(target=run_one, name="f7-A")
    t_b = threading.Thread(target=run_one, name="f7-B")
    t_a.start()
    assert a_inside.wait(timeout=2.0)
    # While A is mid-stage, launch B and give B a chance to contend on the session lock.
    t_b.start()
    threading.Event().wait(0.05)
    # A still inside build_frame -> B must not have entered build_frame concurrently.
    assert max_concurrent_entries == 1, "counter staging overlapped between threads"
    release_a.set()
    t_a.join(timeout=2.0)
    t_b.join(timeout=2.0)
    assert not t_a.is_alive() and not t_b.is_alive()
    assert not errors
    wires = [r.data[0] for r in worker.requests]
    assert sorted(wires) == [0, 1], wires

    # Now 16 threads sending concurrently -> 16 unique sequential counters on wire.
    session2_worker = _Worker()
    session2 = ChannelSession(
        "s-f7b",
        lambda delivery: _attach_worker(session2_worker, delivery),
        _Clock(),
    )
    session2.open()
    session2.drain_control()

    def fast_build(_r: object, _p: object, ctx: Any) -> _Built:
        counter = ctx.counter
        assert counter is not None
        val = counter.peek()
        threading.Event().wait(0.0005)  # amplify race window without lock
        return _Built(bytes([val % 256]), counter)

    monkeypatch.setattr(frame_engine, "build_frame", fast_build)
    lease2 = session2.acquire("exp")
    threads = [
        threading.Thread(
            target=lambda lp=lease2: session2.send_command(lp, proto, "c"),  # type: ignore[arg-type]
            name=f"f7-{i}",
        )
        for i in range(16)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=2.0)
    vals = sorted(r.data[0] for r in session2_worker.requests)
    assert vals == list(range(16)), vals

    session.close()
    session2.close()


def _attach_worker(worker: _Worker, delivery: SessionDelivery) -> _Worker:
    worker.delivery = delivery
    return worker
