"""Builders for A2 hostile device cases ES A-7 and A-10 (real session/service chain)."""

from __future__ import annotations

from collections.abc import Callable

from unit.test_w25_support import FakeClock, FakeHandle, FakeTimer

from protobench.application.exchange import Exchange
from protobench.application.programs import ChannelSessionHandle, ProgramService
from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.ports import ChannelWorkerPort
from protobench.application.transport.session import ChannelSession
from protobench.domain.model.experiment import (
    ExperimentDocument,
    Guard,
    GuardAction,
    Monitor,
    ProtocolRef,
    Role,
    SendSpec,
    Series,
    SeriesSource,
    WaitStep,
)
from protobench.domain.model.layout import Const, Field
from protobench.domain.model.protocol import Command, Protocol
from protobench.domain.program.runner import RunState
from protobench.domain.receive import Received
from protobench.domain.receive.fields import BlockValue
from protobench.domain.transport import Frame, TxStatus

MONITOR_PERIOD_MS = 100
MONITOR_MAX_MISSES = 3
A10_GUARDS = 32
A10_BATCH_COMMITTED = 4_500
JOURNAL_BATCH_COMMITTED = 60_000


def _no_worker(_delivery: SessionDelivery) -> ChannelWorkerPort:
    raise AssertionError("worker must not start when injecting delivery events")


def build_protocol() -> Protocol:
    """Minimal protocol whose command cmdA carries u8 field f1 and wire code 0x01."""
    return Protocol(
        (Const("p", b"\x01"), Field("v", "u8")),
        (Command("cmdA", code=b"\x01", response=(Field("f1", "u8"),)),),
    )


class MonitorFrameHandle(FakeHandle):
    """Handle with explicit protocol snapshot and frame/state subscription surface."""

    def __init__(self, session_id: str, proto: Protocol) -> None:
        super().__init__(session_id)
        self._proto = proto

    def protocol(self) -> Protocol:
        return self._proto

    def subscribe_frames(self, cb: Callable[[object], None]) -> Callable[[], None]:
        return lambda: None

    def subscribe_state(self, cb: Callable[[str], None]) -> Callable[[], None]:
        return lambda: None


def _role() -> Role:
    return Role(
        id="r1",
        protocol=ProtocolRef(id="p", file="p.json"),
        response_timeout_ms=200,
    )


def build_a7_document() -> ExperimentDocument:
    """Safety STOP guard s1 > 10 fed by monitor m1 polling cmdA every 100 ms."""
    return ExperimentDocument(
        id="exp_a7",
        name="A7",
        app_version="0.1.0.0",
        roles=(_role(),),
        series=(Series(id="s1", source=SeriesSource("r1", "cmdA", "f1")),),
        guards=(Guard(id="g1", when="s1 > 10", action=GuardAction.STOP),),
        monitors=(
            Monitor(
                id="m1",
                send=SendSpec(role="r1", command="cmdA"),
                period_ms=MONITOR_PERIOD_MS,
                max_misses=MONITOR_MAX_MISSES,
            ),
        ),
        program=(WaitStep(id="w1", duration_ms=3_600_000),),
    )


def build_a10_document(guards_count: int) -> ExperimentDocument:
    """Program parked in a long wait with guards_count STOP guards."""
    guards = tuple(
        Guard(id=f"g{i}", when="1 > 2", action=GuardAction.STOP) for i in range(guards_count)
    )
    return ExperimentDocument(
        id="exp_a10",
        name="A10",
        app_version="0.1.0.0",
        roles=(_role(),),
        program=(WaitStep(id="w1", duration_ms=3_600_000),),
        guards=guards,
    )


def run_monitor_value(value: float, periods: int = 12) -> tuple[RunState, list[str]]:
    """Drive ProgramService through monitor polls all answered with value."""
    proto = build_protocol()
    clock = FakeClock(1_000_000)
    timer = FakeTimer(clock)
    handle = MonitorFrameHandle("sess-m", proto)
    svc = ProgramService(clock, timer)
    svc.start(build_a7_document(), {"r1": "sess-m"}, {"sess-m": handle})
    try:
        for _ in range(periods):
            clock.now_ns += MONITOR_PERIOD_MS * 1_000_000
            timer.advance_to(clock.now_ns)
            for tx in list(handle.txs):
                tx.finish(TxStatus.ANSWERED, {"f1": value})
            timer.advance_to(clock.now_ns)
            svc.pump()
        runner = svc.runner
        assert runner is not None
        return svc.state, [j.kind for j in runner.journal]
    finally:
        svc.close()


def run_a10_frame_batch(nframes: int, guards_count: int) -> tuple[float, int, RunState]:
    """Push nframes unsolicited frames into real SessionDelivery and run GUI drain+pump.

    Mirrors session_tab.py wiring: ChannelSession.delivery.observer = Exchange.post and
    ChannelSessionHandle subscribing EventKind.FRAME into ProgramService._on_raw_frame.
    Returns (combined GUI-thread slot ms, runner journal length, run state).
    """
    import time

    proto = build_protocol()
    clock = FakeClock(1_000_000)
    session = ChannelSession("sess-a10", _no_worker, clock)
    exchange_log = Exchange("sess-a10")
    session.delivery.observer = exchange_log.post
    handle = ChannelSessionHandle(session, "run", proto)
    svc = ProgramService(clock, FakeTimer(clock))
    svc.start(
        build_a10_document(guards_count),
        {"r1": session.session_id},
        {session.session_id: handle},
    )
    try:
        rec = Received(
            wire=b"\x01\x2a",
            logical=b"\x2a",
            t_ns=1_000_000,
            values=(BlockValue("f1", "cmdA.f1", "u8", 0, 1, 42.0, b"\x2a", field=True),),
            command_id="cmdA",
            unsolicited=True,
            decoded_response=True,
        )
        for _ in range(nframes):
            session.delivery.put(Frame(1_000_000, b"\x01\x2a", None, "", rec))
        t0 = time.perf_counter()
        session.drain_control()
        svc.pump()
        slot_ms = (time.perf_counter() - t0) * 1000.0
        runner = svc.runner
        assert runner is not None
        return slot_ms, len(runner.journal), svc.state
    finally:
        svc.close()


def run_unsolicited_journal_flood(nframes: int, batch: int = 10_000) -> tuple[int, float]:
    """Feed nframes unsolicited frames via session drain+pump; return (journal len, heap MiB).

    Uses tracemalloc retained allocation delta after gc so pre-existing free pymalloc
    arenas cannot hide unbounded retention (and tracemalloc.stop is always restored).
    """
    import gc
    import tracemalloc

    proto = build_protocol()
    clock = FakeClock(1_000_000)
    timer = FakeTimer(clock)
    session = ChannelSession("sess-j", _no_worker, clock)
    handle = ChannelSessionHandle(session, "run", proto)
    svc = ProgramService(clock, timer)
    svc.start(
        build_a10_document(0),
        {"r1": session.session_id},
        {session.session_id: handle},
    )
    try:
        rec_warm = Received(
            wire=b"\x01\x2a",
            logical=b"\x2a",
            t_ns=1_000_000,
            command_id="cmdA",
            unsolicited=True,
        )
        for k in range(batch):
            session.delivery.put(Frame(1_000_000 + k, b"\x01\x2a", None, "", rec_warm))
        session.drain_control()
        svc.pump()
        gc.collect()
        tracemalloc.start()
        base_mem = tracemalloc.get_traced_memory()[0]
        sent = 0
        while sent < nframes:
            step = min(batch, nframes - sent)
            rec = Received(
                wire=b"\x01\x2a",
                logical=b"\x2a",
                t_ns=1_000_000 + sent,
                command_id="cmdA",
                unsolicited=True,
            )
            for k in range(step):
                session.delivery.put(Frame(1_000_000 + sent + k, b"\x01\x2a", None, "", rec))
            session.drain_control()
            svc.pump()
            sent += step
        gc.collect()
        cur_mem = tracemalloc.get_traced_memory()[0]
        tracemalloc.stop()
        runner = svc.runner
        assert runner is not None
        return len(runner.journal), (cur_mem - base_mem) / float(2**20)
    finally:
        if tracemalloc.is_tracing():
            tracemalloc.stop()
        svc.close()
