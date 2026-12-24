"""W27 acceptance on simulator: ES T6, ES T8 and ES T10 (wire order, bound, non-overlap)."""

from __future__ import annotations

import importlib
import struct
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from protobench.application.frame_engine import build_frame
from protobench.application.ports import TimerHandle
from protobench.application.programs import ChannelSessionHandle, PerfCounterClock, ProgramService
from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.session import ChannelSession, EventKind
from protobench.domain.model.layout import Const, Field
from protobench.domain.model.protocol import Command as ProtoCommand, Match
from protobench.domain.model.protocol import Protocol as ProtocolSpec
from protobench.domain.network import TcpSettings
from protobench.domain.program.runner import (
    Cancel,
    Done,
    ProgramRunner,
    ProtocolPin,
    RunOutcome,
    SendAt,
    StopCommand,
    TimerEvent,
    TxDoneEvent,
    TxOutcome,
)
from protobench.domain.receive import ResponsePlan
from protobench.domain.resolve.resolver import resolve
from protobench.domain.simulator.device import Perfect
from protobench.domain.transport import TransactionDone, TransactionSent, TxStatus
from protobench.infrastructure.formats import Codec
from protobench.infrastructure.simulator_net import tcp_server
from protobench.infrastructure.transports.tcp.backend import TcpClientBackend
from protobench.infrastructure.transports.worker import ChannelWorker

NS = 1_000_000
_LOCAL = "127.0.0.1"

_REQ_LEN = {0x10: 2, 0x11: 1, 0x20: 1, 0x30: 1, 0x31: 1, 0x32: 1, 0x40: 1, 0x41: 1}
_CODE_NAME = {
    0x10: "heat",
    0x11: "runaway",
    0x20: "read_t",
    0x30: "off",
    0x31: "lamp_off",
    0x32: "lamp_on",
    0x40: "work_a",
    0x41: "work_b",
}


def protocol_spec() -> ProtocolSpec:
    def resp() -> dict[str, Any]:
        return {
            "match": {"mode": "echo"},
            "layout": {
                "blocks": [
                    {"id": "rc", "kind": "code"},
                    {"id": "v", "kind": "field", "type": "f32"},
                ]
            },
        }

    tree: dict[str, Any] = {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "protocol": {"id": "w27_thermostat", "name": "W27 thermostat simulator"},
        "defaults": {
            "layout": {
                "blocks": [
                    {"id": "cmd", "kind": "code"},
                    {"id": "body", "kind": "payload"},
                ]
            },
            "receive": {"mode": "fixed", "size": 5},
            "timing": {"response_timeout_ms": 200, "retries": 0},
            "byte_order": "big",
        },
        "commands": [
            {
                "id": "heat",
                "code": "10",
                "params": [{"id": "level", "type": "u8", "default": 1}],
                "payload": [{"id": "lvl", "kind": "field", "param": "level", "type": "u8"}],
                "response": resp(),
            },
            {"id": "runaway", "code": "11", "response": resp()},
            {"id": "read_t", "code": "20", "response": resp()},
            {"id": "off", "code": "30", "response": resp()},
            {"id": "lamp_off", "code": "31", "response": resp()},
            {"id": "lamp_on", "code": "32", "response": resp()},
            {"id": "work_a", "code": "40", "response": resp()},
            {"id": "work_b", "code": "41", "response": resp()},
        ],
    }
    for c in tree["commands"]:
        c["name"] = c["id"]
    return Codec(importlib.import_module).validate(tree).protocol


def _byteorder(proto: ProtocolSpec) -> str:
    val = resolve(proto, "read_t").settings.byte_order
    raw = getattr(val, "value", val)
    return "little" if raw == "little" else "big"


class ThermostatSimDevice(Perfect):
    """Thread-safe simulator device: runaway ramp to exactly 96.0 C, cleanup and wire log."""

    def __init__(
        self,
        proto: ProtocolSpec,
        *,
        reply_delay_ns: int = 2_000_000,
        ramp_ms: float = 300.0,
        start_temp: float = 20.0,
    ) -> None:
        super().__init__()
        self._lock = threading.RLock()
        self.proto = proto
        self.byteorder = _byteorder(proto)
        self.reply_delay_ns = reply_delay_ns
        self.ramp_ns = int(ramp_ms * NS)
        self.start_temp = start_temp
        self.temp_c = start_temp
        self.start_temp_at_runaway = start_temp
        self.runaway = False
        self.runaway_start_ns: int | None = None
        self.cross_96_ns: int | None = None
        self.heating = False
        self.lamp_on = False
        self.wire: list[tuple[str, int, bytes]] = []
        self._rx = bytearray()
        self.work_count = 0

    def _temp_at_locked(self, t_ns: int) -> float:
        if self.runaway and self.runaway_start_ns is not None:
            elapsed = max(0, t_ns - self.runaway_start_ns)
            start_t = self.start_temp_at_runaway
            if elapsed >= self.ramp_ns:
                return 96.0
            return start_t + (96.0 - start_t) * (elapsed / self.ramp_ns)
        return self.temp_c

    def temp_at(self, t_ns: int) -> float:
        with self._lock:
            return self._temp_at_locked(t_ns)

    def push_spontaneous(self, v: float) -> None:
        frame = b"\x99" + struct.pack(">f" if self.byteorder == "big" else "<f", v)
        with self._lock:
            self.add_response(frame, 0)

    def consume(self, data: bytes, now_ns: int, ready_ns: int = 0) -> None:
        with self._lock:
            self._rx.extend(data)
            while self._rx and self._rx[0] in _REQ_LEN:
                need = _REQ_LEN[self._rx[0]]
                if len(self._rx) < need:
                    return
                frame = bytes(self._rx[:need])
                del self._rx[:need]
                code = frame[0]
                name = _CODE_NAME[code]
                self.wire.append((name, now_ns, frame))
                self.temp_c = self._temp_at_locked(now_ns)
                val = 0.0
                if name == "heat":
                    self.heating = True
                    self.temp_c = min(95.0, self.temp_c + 0.5 * frame[1])
                    val = self.temp_c
                elif name == "runaway":
                    self.runaway = True
                    self.runaway_start_ns = now_ns
                    self.start_temp_at_runaway = self.temp_c
                    self.cross_96_ns = now_ns + self.ramp_ns
                    val = self.temp_c
                elif name == "read_t":
                    self.temp_c = self._temp_at_locked(now_ns)
                    val = self.temp_c
                elif name == "off":
                    self.heating = False
                    self.runaway = False
                    val = 0.0
                elif name == "lamp_off":
                    self.lamp_on = False
                    val = 0.0
                elif name == "lamp_on":
                    self.lamp_on = True
                    val = 1.0
                elif name in ("work_a", "work_b"):
                    self.work_count += 1
                    val = float(self.work_count)
                fmt = ">f" if self.byteorder == "big" else "<f"
                reply = bytes([code]) + struct.pack(fmt, float(val))
                self.add_response(reply, ready_ns + self.reply_delay_ns)

    def produce(self, size: int, now_ns: int) -> Any:
        with self._lock:
            return super().produce(size, now_ns)


class _MainTimerHandle:
    def __init__(self, owner: "_MainTimer", entry_id: int) -> None:
        self._owner = owner
        self._id = entry_id

    def cancel(self) -> None:
        self._owner.cancel(self._id)


class _MainTimer:
    """Timer port executed synchronously on the test thread."""

    def __init__(self, clock: PerfCounterClock) -> None:
        self.clock = clock
        self._next = 0
        self._items: dict[int, tuple[int, Callable[[], None]]] = {}

    def call_at(self, t_ns: int, cb: Callable[[], None]) -> TimerHandle:
        self._next += 1
        self._items[self._next] = (t_ns, cb)
        return _MainTimerHandle(self, self._next)

    def cancel(self, entry_id: int) -> None:
        self._items.pop(entry_id, None)

    def run_due(self) -> int:
        now = self.clock.monotonic_ns()
        due = sorted((t, k) for k, (t, _cb) in self._items.items() if t <= now)
        for _t, key in due:
            item = self._items.pop(key, None)
            if item is not None:
                item[1]()
        return len(due)


class _TcpSession:
    def __init__(self, sid: str, proto: ProtocolSpec, server: Any, clock: PerfCounterClock) -> None:
        self.sid = sid
        self.clock = clock

        def factory(delivery: SessionDelivery) -> ChannelWorker:
            return ChannelWorker(
                lambda: TcpClientBackend(
                    TcpSettings(port=server.port, host=_LOCAL), platform=sys.platform
                ),
                delivery,
                clock,
                read_quantum_s=0.002,
            )

        self.session = ChannelSession(sid, factory, clock)
        self.handle = ChannelSessionHandle(self.session, f"w27-{sid}", proto)

    def open(self) -> None:
        self.session.open()
        deadline = time.perf_counter() + 5.0
        while self.session.state.value != "open" and time.perf_counter() < deadline:
            self.pump_once()
            time.sleep(0.003)
        assert self.session.state.value == "open"

    def pump_once(self) -> None:
        self.session.drain_control()
        self.session.drain_bulk(self.clock.monotonic_ns(), force=True)

    def close(self) -> None:
        try:
            self.handle.release()
        except Exception:
            pass
        try:
            self.session.close()
        except Exception:
            pass
        deadline = time.perf_counter() + 2.0
        while time.perf_counter() < deadline:
            self.session.drain_control()
            if self.session.state.value in ("closed", "failed"):
                break
            time.sleep(0.005)


@pytest.fixture(scope="module")
def proto() -> ProtocolSpec:
    return protocol_spec()


def _pump_until(
    sessions: list[_TcpSession],
    timer: _MainTimer,
    predicate: Callable[[], bool],
    timeout_s: float = 20.0,
) -> bool:
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        for s in sessions:
            s.pump_once()
        timer.run_due()
        if predicate():
            return True
        time.sleep(0.001)
    for s in sessions:
        s.pump_once()
    timer.run_due()
    return predicate()


# --- ES T6 ------------------------------------------------------------------


def test_w27_es_t6_emergency_stop_during_settle_cleanup_next_on_each_wire(
    proto: ProtocolSpec,
) -> None:
    from integration.w26_s5_fixtures import ServerLoop
    from protobench.domain.program.runner import CleanupVerdict
    from protobench.domain.model.experiment import (
        CleanupBlock,
        ExperimentDocument,
        Monitor,
        Role,
        SendSpec,
        SendStep,
        Series,
        SeriesSource,
        SettleStep,
    )

    dev_a = ThermostatSimDevice(proto, reply_delay_ns=3_000_000)
    dev_b = ThermostatSimDevice(proto, reply_delay_ns=3_000_000)
    clock = PerfCounterClock()
    timer = _MainTimer(clock)
    sessions: list[_TcpSession] = []
    with tcp_server(dev_a, host=_LOCAL) as srv_a, tcp_server(dev_b, host=_LOCAL) as srv_b:
        loop_a = ServerLoop(srv_a)
        loop_b = ServerLoop(srv_b)
        loop_a.__enter__()
        loop_b.__enter__()
        try:
            sa = _TcpSession("s_th", proto, srv_a, clock)
            sb = _TcpSession("s_lamp", proto, srv_b, clock)
            sessions = [sa, sb]
            sa.open()
            sb.open()

            roles = tuple(
                Role(
                    id=rid,
                    response_timeout_ms=150,
                    cleanup=CleanupBlock(
                        deadline_ms=3000,
                        steps=(
                            SendStep(
                                id=f"c_{rid}",
                                send=SendSpec(
                                    role=rid,
                                    command="off" if rid == "th" else "lamp_off",
                                    timeout_ms=200,
                                ),
                            ),
                        ),
                    ),
                )
                for rid in ("th", "lamp")
            )
            doc = ExperimentDocument(
                id="t6",
                name="T6",
                app_version="0.1.0.0",
                roles=roles,
                series=(Series(id="t_series", source=SeriesSource("th", "read_t", "v")),),
                monitors=(
                    Monitor(
                        id="m_th",
                        send=SendSpec(role="th", command="read_t", timeout_ms=80),
                        period_ms=40,
                        max_misses=10,
                    ),
                    Monitor(
                        id="m_lamp",
                        send=SendSpec(role="lamp", command="read_t", timeout_ms=80),
                        period_ms=50,
                        max_misses=10,
                    ),
                ),
                program=(
                    SendStep(
                        id="heat1",
                        send=SendSpec(
                            role="th", command="heat", params=(("level", 2),), timeout_ms=200
                        ),
                    ),
                    SettleStep(
                        id="st",
                        value="t_series",
                        tolerance=0.001,
                        hold_ms=10_000,
                        timeout_ms=60_000,
                        target="100.0",
                    ),
                ),
            )
            after_stop_actions: list[Any] = []
            stopped_flag = False

            def _listener(action: Any) -> None:
                if stopped_flag:
                    after_stop_actions.append(action)

            svc = ProgramService(clock, timer, listener=_listener)
            svc.start(
                doc, {"th": "s_th", "lamp": "s_lamp"}, {"s_th": sa.handle, "s_lamp": sb.handle}
            )

            assert _pump_until(
                sessions,
                timer,
                lambda: (
                    len(dev_a.wire) >= 8
                    and len(dev_b.wire) >= 6
                    and svc.runner is not None
                    and svc.runner._active is not None
                    and svc.runner._active.kind == "settle"
                ),
                timeout_s=15.0,
            ), (dev_a.wire[-5:], dev_b.wire[-5:], svc.state)

            stop_at_ns = clock.monotonic_ns()
            stopped_flag = True
            svc.on_event(StopCommand(at_ns=stop_at_ns, emergency=True))

            assert _pump_until(sessions, timer, lambda: svc.done is not None, timeout_s=10.0)
            assert svc.done is not None and svc.done.outcome is RunOutcome.STOPPED
            assert svc.done.verdicts.get("th") is CleanupVerdict.DONE
            assert svc.done.verdicts.get("lamp") is CleanupVerdict.DONE

            names_a = [w[0] for w in dev_a.wire]
            names_b = [w[0] for w in dev_b.wire]
            assert "off" in names_a and "lamp_off" in names_b
            first_off = names_a.index("off")
            first_lamp_off = names_b.index("lamp_off")
            assert names_a[first_off:] == ["off"], names_a
            prog_after = [
                a for a in after_stop_actions if isinstance(a, SendAt) and not a.is_cleanup
            ]
            assert prog_after == []
            for sid in ("s_th", "s_lamp"):
                seq = [
                    a
                    for a in after_stop_actions
                    if (isinstance(a, Cancel) and a.session_id == sid and a.request_id is None)
                    or (isinstance(a, SendAt) and a.session_id == sid and a.is_cleanup)
                ]
                assert seq and isinstance(seq[0], Cancel), (sid, seq)
                cleanup_seq = [a for a in seq if isinstance(a, SendAt)]
                assert len(cleanup_seq) == 1, (sid, cleanup_seq)
            assert names_b[first_lamp_off:] == ["lamp_off"], names_b

            # Simulator-side timestamps: frames handed to device after stop are cleanup only.
            # Every command from first cleanup onward is cleanup on that wire, and the
            # immediately preceding command is a non-cleanup command.
            assert first_off >= 1 and first_lamp_off >= 1
            assert names_a[first_off - 1] != "off" and names_b[first_lamp_off - 1] != "lamp_off"
        finally:
            for s in sessions:
                s.close()
            loop_a.__exit__(None, None, None)
            loop_b.__exit__(None, None, None)


# --- ES T8 ------------------------------------------------------------------


def test_w27_es_t8_virtual_clock_guard_bound_within_period_plus_exchange_timeout(
    proto: ProtocolSpec,
) -> None:
    from protobench.domain.model.experiment import (
        CleanupBlock,
        ExperimentDocument,
        Guard,
        GuardAction,
        Monitor,
        Role,
        SendSpec,
        SendStep,
        Series,
        SeriesSource,
        WaitStep,
    )

    monitor_period_ms = 100
    exchange_timeout_ms = 60
    reply_latency_ms = 20
    dev = ThermostatSimDevice(
        proto, reply_delay_ns=reply_latency_ms * NS, ramp_ms=400.0, start_temp=20.0
    )
    roles = (
        Role(
            id="th",
            response_timeout_ms=exchange_timeout_ms,
            cleanup=CleanupBlock(
                deadline_ms=2000,
                steps=(
                    SendStep(id="c_off", send=SendSpec(role="th", command="off", timeout_ms=50)),
                ),
            ),
        ),
    )
    guard = Guard(id="g_runaway", when="th.read_t.v >= 96.0", action=GuardAction.EMERGENCY_STOP)
    doc = ExperimentDocument(
        id="t8v",
        name="T8 virtual",
        app_version="0.1.0.0",
        roles=roles,
        series=(Series(id="t_series", source=SeriesSource("th", "read_t", "v")),),
        monitors=(
            Monitor(
                id="m1",
                send=SendSpec(role="th", command="read_t", timeout_ms=exchange_timeout_ms),
                period_ms=monitor_period_ms,
            ),
        ),
        guards=(guard,),
        program=(
            SendStep(id="start_r", send=SendSpec(role="th", command="runaway", timeout_ms=50)),
            WaitStep(id="w_long", duration_ms=600_000),
        ),
    )
    bmap = {"th": "s_th"}
    pins = {"s_th": ProtocolPin(default_timeout_ms=exchange_timeout_ms)}
    t0 = 10_000_000_000
    r = ProgramRunner.start(doc, pins, t0, bindings=bmap)
    now = t0
    pending: list[tuple[int, int, SendAt]] = []
    done_seen = False

    def handle_actions(acts: list[Any]) -> None:
        nonlocal done_seen
        for a in acts:
            if isinstance(a, SendAt):
                built = build_frame(resolve(proto, a.command_id), dict(a.params))
                dev.consume(built.wire, now, now)
                if a.expect_response:
                    pending.append((now + reply_latency_ms * NS, a.request_id, a))
            elif isinstance(a, Cancel):
                for item in list(pending):
                    _due, rid, act = item
                    if (
                        a.request_id is None and act.session_id == a.session_id
                    ) or a.request_id == rid:
                        pending.remove(item)
            elif isinstance(a, Done):
                done_seen = True

    handle_actions(r.next_actions())
    cross_96_ns = dev.cross_96_ns
    assert cross_96_ns is not None

    steps = 0
    while not done_seen and steps < 100_000:
        steps += 1
        nt = r.next_timer_ns()
        next_reply = min((p[0] for p in pending), default=None)
        candidates = [x for x in (nt, next_reply) if x is not None]
        assert candidates, "virtual T8 run stalled with no timer or reply"
        now = max(now + 1, min(candidates))
        for due, rid, _act in sorted([p for p in pending if p[0] <= now]):
            pending.remove((due, rid, _act))
            val = dev.temp_at(due)
            r.on_event(
                TxDoneEvent(
                    rid,
                    TxOutcome.ANSWERED,
                    at_ns=due,
                    values={"v": val},
                    sent_at_ns=due - reply_latency_ms * NS,
                )
            )
            handle_actions(r.next_actions())
        if nt is not None and nt <= now and not done_seen and r.state.value not in ("finished",):
            r.on_event(TimerEvent(now))
            handle_actions(r.next_actions())

    assert done_seen and r.state.value == "finished"
    assert r.outcome is RunOutcome.STOPPED
    stop_journal_ns = next(
        j.run_ns for j in r.journal if j.kind == "state" and j.detail == "stopping"
    )
    t_stop_abs = t0 + stop_journal_ns
    bound_ms = monitor_period_ms + exchange_timeout_ms
    measured_from_cross_ms = (t_stop_abs - cross_96_ns) / NS
    assert t_stop_abs >= cross_96_ns
    assert 0.0 <= measured_from_cross_ms <= bound_ms, (
        measured_from_cross_ms,
        cross_96_ns,
        t_stop_abs,
    )

    cleanup_names = [e.detail for e in r.journal if e.kind == "cleanup_send"]
    assert cleanup_names and cleanup_names[0] == "off"
    print(
        f"\nT8_VIRTUAL measured_from_cross_ms={measured_from_cross_ms:.3f} "
        f"bound_ms={bound_ms} period_ms={monitor_period_ms} timeout_ms={exchange_timeout_ms}"
    )


def test_w27_es_t8_simulator_thermostat_runaway_to_96_over_tcp(proto: ProtocolSpec) -> None:
    from integration.w26_s5_fixtures import ServerLoop
    from protobench.domain.program.runner import CleanupVerdict
    from protobench.domain.model.experiment import (
        CleanupBlock,
        ExperimentDocument,
        Guard,
        GuardAction,
        Monitor,
        Role,
        SendSpec,
        SendStep,
        Series,
        SeriesSource,
        WaitStep,
    )

    dev = ThermostatSimDevice(proto, reply_delay_ns=2_000_000, ramp_ms=250.0, start_temp=20.0)
    clock = PerfCounterClock()
    timer = _MainTimer(clock)
    with tcp_server(dev, host=_LOCAL) as srv:
        loop = ServerLoop(srv)
        loop.__enter__()
        s = _TcpSession("s_th", proto, srv, clock)
        try:
            s.open()
            doc = ExperimentDocument(
                id="t8tcp",
                name="T8 TCP",
                app_version="0.1.0.0",
                roles=(
                    Role(
                        id="th",
                        response_timeout_ms=100,
                        cleanup=CleanupBlock(
                            deadline_ms=3000,
                            steps=(
                                SendStep(
                                    id="c_off",
                                    send=SendSpec(role="th", command="off", timeout_ms=150),
                                ),
                            ),
                        ),
                    ),
                ),
                series=(Series(id="t_series", source=SeriesSource("th", "read_t", "v")),),
                monitors=(
                    Monitor(
                        id="m1",
                        send=SendSpec(role="th", command="read_t", timeout_ms=80),
                        period_ms=50,
                        max_misses=5,
                    ),
                ),
                guards=(
                    Guard(id="g96", when="th.read_t.v >= 96.0", action=GuardAction.EMERGENCY_STOP),
                ),
                program=(
                    SendStep(
                        id="r_go", send=SendSpec(role="th", command="runaway", timeout_ms=150)
                    ),
                    WaitStep(id="w_long", duration_ms=600_000),
                ),
            )
            svc = ProgramService(clock, timer)
            svc.start(doc, {"th": "s_th"}, {"s_th": s.handle})
            assert _pump_until([s], timer, lambda: svc.done is not None, timeout_s=15.0)
            assert svc.done is not None and svc.done.outcome is RunOutcome.STOPPED
            assert svc.done.verdicts["th"] is CleanupVerdict.DONE
            names = [w[0] for w in dev.wire]
            assert names[0] == "runaway" and names[-1] == "off"
            assert "read_t" in names
            assert "read_t" not in names[names.index("off") + 1 :]
            assert dev.temp_at(dev.wire[-1][1]) == 96.0
        finally:
            s.close()
            loop.__exit__(None, None, None)


# --- ES T10 -----------------------------------------------------------------


def test_w27_es_t10_three_roles_one_session_shared_never_overlap_and_completes(
    proto: ProtocolSpec,
) -> None:
    from integration.w26_s5_fixtures import ServerLoop
    from protobench.domain.model.experiment import (
        Branch,
        CleanupBlock,
        ExperimentDocument,
        LoopStep,
        ParallelStep,
        Role,
        SendSpec,
        SendStep,
    )
    from protobench.domain.program.runner import CleanupVerdict as CV

    dev_a = ThermostatSimDevice(proto, reply_delay_ns=6_000_000)
    dev_b = ThermostatSimDevice(proto, reply_delay_ns=4_000_000)
    clock = PerfCounterClock()
    timer = _MainTimer(clock)
    with tcp_server(dev_a, host=_LOCAL) as srv_a, tcp_server(dev_b, host=_LOCAL) as srv_b:
        loop_a = ServerLoop(srv_a)
        loop_b = ServerLoop(srv_b)
        loop_a.__enter__()
        loop_b.__enter__()
        sessions: list[_TcpSession] = []
        try:
            shared = _TcpSession("s_shared", proto, srv_a, clock)
            other = _TcpSession("s_other", proto, srv_b, clock)
            sessions = [shared, other]
            shared.open()
            other.open()

            intervals: list[tuple[int, int, int]] = []
            starts: dict[int, int] = {}

            def _rec(ev: Any) -> None:
                if isinstance(ev, TransactionSent):
                    starts[ev.tx_id] = ev.sent_at_ns
                elif isinstance(ev, TransactionDone):
                    st = starts.pop(ev.tx_id, ev.sent_at_ns)
                    en = ev.received_at_ns or clock.monotonic_ns()
                    if st is not None and ev.status is TxStatus.ANSWERED:
                        intervals.append((int(st), int(en), ev.tx_id))

            unsub = shared.session.subscribe(frozenset({EventKind.TRANSACTION}), _rec)

            roles = tuple(
                Role(
                    id=rid,
                    response_timeout_ms=300,
                    cleanup=CleanupBlock(
                        deadline_ms=3000,
                        steps=(
                            SendStep(
                                id=f"c_{rid}",
                                send=SendSpec(
                                    role=rid,
                                    command="off" if rid != "r3" else "lamp_off",
                                    timeout_ms=200,
                                ),
                            ),
                        ),
                    ),
                )
                for rid in ("r1", "r2", "r3")
            )
            doc = ExperimentDocument(
                id="t10",
                name="T10",
                app_version="0.1.0.0",
                roles=roles,
                program=(
                    ParallelStep(
                        id="par",
                        timeout_ms=8000,
                        branches=(
                            Branch(
                                "b1",
                                (
                                    LoopStep(
                                        id="lp1",
                                        count=8,
                                        steps=(
                                            SendStep(
                                                id="s_a",
                                                send=SendSpec(
                                                    role="r1", command="work_a", timeout_ms=500
                                                ),
                                            ),
                                        ),
                                    ),
                                ),
                            ),
                            Branch(
                                "b2",
                                (
                                    LoopStep(
                                        id="lp2",
                                        count=8,
                                        steps=(
                                            SendStep(
                                                id="s_b",
                                                send=SendSpec(
                                                    role="r2", command="work_b", timeout_ms=500
                                                ),
                                            ),
                                        ),
                                    ),
                                ),
                            ),
                            Branch(
                                "b3",
                                (
                                    LoopStep(
                                        id="lp3",
                                        count=8,
                                        steps=(
                                            SendStep(
                                                id="s_c",
                                                send=SendSpec(
                                                    role="r3", command="lamp_on", timeout_ms=500
                                                ),
                                            ),
                                        ),
                                    ),
                                ),
                            ),
                        ),
                    ),
                ),
            )
            svc = ProgramService(clock, timer)
            svc.start(
                doc,
                {"r1": "s_shared", "r2": "s_shared", "r3": "s_other"},
                {"s_shared": shared.handle, "s_other": other.handle},
            )
            assert _pump_until(sessions, timer, lambda: svc.done is not None, timeout_s=25.0)
            unsub()

            assert svc.done is not None and svc.done.outcome is RunOutcome.COMPLETED
            assert svc.done.verdicts == {"r1": CV.DONE, "r2": CV.DONE, "r3": CV.DONE}
            assert svc.runner is not None
            assert svc.runner._bmap["r1"] == "s_shared" and svc.runner._bmap["r2"] == "s_shared"

            assert len(intervals) >= 18, len(intervals)
            ordered = sorted(intervals, key=lambda iv: iv[0])
            for i in range(1, len(ordered)):
                prev_end = ordered[i - 1][1]
                cur_start = ordered[i][0]
                assert cur_start >= prev_end, (i, ordered[i - 1], ordered[i])

            names_a = [w[0] for w in dev_a.wire]
            assert names_a.count("work_a") == 8 and names_a.count("work_b") == 8
            assert (
                names_a.count("off") == 2
            )  # both r1 and r2 cleanup blocks ran on shared session A
            names_b = [w[0] for w in dev_b.wire]
            assert names_b.count("lamp_on") == 8 and names_b.count("lamp_off") == 1
        finally:
            for s in sessions:
                s.close()
            loop_a.__exit__(None, None, None)
            loop_b.__exit__(None, None, None)


# --- wait_frame on real simulator unsolicited frame (D15) -------------------


def test_w27_wait_frame_receives_real_simulator_unsolicited_frame(proto: ProtocolSpec) -> None:
    from integration.w26_s5_fixtures import ServerLoop
    from protobench.domain.model.experiment import (
        ExperimentDocument,
        LogStep,
        Role,
        SetStep,
        Variable,
        VariableType,
        WaitFrameStep,
    )
    from protobench.domain.model.protocol import Protocol as PModel

    dev = ThermostatSimDevice(proto)
    clock = PerfCounterClock()
    timer = _MainTimer(clock)
    with tcp_server(dev, host=_LOCAL) as srv:
        loop = ServerLoop(srv)
        loop.__enter__()
        s = _TcpSession("s_wf", proto, srv, clock)
        try:
            s.open()
            push_field = Field("v", "f32")
            push_cmd = ProtoCommand(
                "push",
                None,
                response=(Const("head", b"\x99"), push_field),
                direction="unsolicited",
                match=Match("fixed", offset=0, expected=b"\x99"),
            )
            settings = resolve(proto, "read_t").settings
            pmodel = PModel((), (push_cmd,), settings)
            push_plan = ResponsePlan.for_command(resolve(pmodel, "push"), message=True)
            ambient = ResponsePlan.for_ambient(settings, (push_plan,))
            s.session.set_inbound(ambient)

            doc = ExperimentDocument(
                id="wf_tcp",
                name="wf_tcp",
                app_version="0.1.0.0",
                roles=(Role(id="r1", response_timeout_ms=500),),
                variables=(Variable(id="out_v", type=VariableType.FLOAT, initial=0.0),),
                program=(
                    WaitFrameStep(id="wf", role="r1", command="push", timeout_ms=5000),
                    SetStep(id="st_v", variable="out_v", value="r1.push.v"),
                    LogStep(id="lg", message="frame_received"),
                ),
            )
            svc = ProgramService(clock, timer)
            svc.start(doc, {"r1": "s_wf"}, {"s_wf": s.handle})
            assert not _pump_until([s], timer, lambda: svc.done is not None, timeout_s=0.08)
            dev.push_spontaneous(37.25)
            assert _pump_until([s], timer, lambda: svc.done is not None, timeout_s=8.0)
            assert svc.done is not None and svc.done.outcome is RunOutcome.COMPLETED
            assert svc.runner is not None and svc.runner.variables["out_v"] == 37.25
        finally:
            s.close()
            loop.__exit__(None, None, None)
