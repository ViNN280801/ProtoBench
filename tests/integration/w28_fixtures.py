"""W28 simulator fixtures: model thermostat/photometer devices on TCP and virtual wire.

Virtual fixtures drive real ``Device`` instances with real ``build_frame`` wire bytes and
real protocol reply layouts on a deterministic virtual clock; TCP fixtures run real
``ChannelSession`` + ``ChannelWorker`` threads against ``simulator_net.tcp_server``.
"""

from __future__ import annotations

import importlib
import struct
import sys
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from protobench.application.frame_engine import build_frame
from protobench.application.ports import Clock, TimerHandle, TransactionHandle
from protobench.application.programs import ChannelSessionHandle, PerfCounterClock
from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.session import ChannelSession, SessionStateError
from protobench.domain.expr import Value
from protobench.domain.model.experiment import ExperimentDocument
from protobench.domain.model.protocol import Overrides, Protocol
from protobench.domain.network import TcpSettings
from protobench.domain.resolve.resolver import resolve
from protobench.domain.simulator.device import Faults, Perfect
from protobench.domain.transport import TxStatus
from protobench.infrastructure.formats import Codec, ExperimentCodec
from protobench.infrastructure.simulator_net import Server, tcp_server
from protobench.infrastructure.transports.tcp.backend import TcpClientBackend
from protobench.infrastructure.transports.worker import ChannelWorker, ReconnectPolicy

NS = 1_000_000
LOCAL_HOST = "127.0.0.1"

TH_PROTOCOL_ID = "w28_thermostat"
PH_PROTOCOL_ID = "w28_photometer"
BAD_PROTOCOL_ID = "w28_photometer_incompatible"

TH_CODES = {0x10: "set_t", 0x20: "read_t", 0x30: "lamp_off"}
TH_REQ_LEN = {0x10: 3, 0x20: 1, 0x30: 1}
PH_CODES = {0x10: "start", 0x20: "measure", 0x13: "lamp_off"}
PH_REQ_LEN = {0x10: 1, 0x20: 1, 0x13: 1}


def _resp(field_name: str) -> dict[str, Any]:
    return {
        "match": {"mode": "echo"},
        "layout": {
            "blocks": [
                {"id": "rc", "kind": "code"},
                {"id": field_name, "kind": "field", "type": "f32"},
                {"id": "status", "kind": "field", "type": "u8"},
            ]
        },
    }


def thermostat_protocol_tree() -> dict[str, Any]:
    return {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "protocol": {"id": TH_PROTOCOL_ID, "name": "W28 thermostat simulator"},
        "defaults": {
            "layout": {
                "blocks": [
                    {"id": "cmd", "kind": "code"},
                    {"id": "body", "kind": "payload"},
                ]
            },
            "receive": {"mode": "fixed", "size": 6},
            "timing": {"response_timeout_ms": 500, "retries": 0},
            "byte_order": "big",
        },
        "commands": [
            {
                "id": "set_t",
                "name": "Set bath temperature",
                "code": "10",
                "params": [{"id": "target", "type": "u16", "default": 25}],
                "payload": [{"id": "t_b", "kind": "field", "param": "target", "type": "u16"}],
                "response": _resp("temp"),
            },
            {
                "id": "read_t",
                "name": "Read bath temperature",
                "code": "20",
                "response": _resp("temp"),
            },
            {
                "id": "lamp_off",
                "name": "Thermostat lamp off",
                "code": "30",
                "response": _resp("temp"),
            },
        ],
    }


def photometer_protocol_tree(
    proto_id: str = PH_PROTOCOL_ID, *, compatible: bool = True
) -> dict[str, Any]:
    commands: list[dict[str, Any]] = [
        {"id": "start", "name": "Start measurement", "code": "10", "response": _resp("a")},
        {"id": "lamp_off", "name": "Photometer lamp off", "code": "13", "response": _resp("a")},
    ]
    if compatible:
        commands.append(
            {"id": "measure", "name": "Measure absorbance", "code": "20", "response": _resp("a")}
        )
    else:
        commands.append(
            {"id": "probe_only", "name": "Foreign probe", "code": "21", "response": _resp("a")}
        )
    return {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "protocol": {"id": proto_id, "name": "W28 photometer simulator"},
        "defaults": {
            "layout": {
                "blocks": [
                    {"id": "cmd", "kind": "code"},
                    {"id": "body", "kind": "payload"},
                ]
            },
            "receive": {"mode": "fixed", "size": 6},
            "timing": {"response_timeout_ms": 500, "retries": 0},
            "byte_order": "big",
        },
        "commands": commands,
    }


def _load_module(name: str) -> Any:
    return importlib.import_module(name)


def load_protocol(tree: dict[str, Any]) -> Protocol:
    return Codec(_load_module).validate(tree).protocol


def thermostat_protocol() -> Protocol:
    return load_protocol(thermostat_protocol_tree())


def photometer_protocol(proto_id: str = PH_PROTOCOL_ID, *, compatible: bool = True) -> Protocol:
    return load_protocol(photometer_protocol_tree(proto_id, compatible=compatible))


def model_absorbance(temp_c: float) -> float:
    return 0.5 + 0.02 * (temp_c - 25.0)


class WireSimBase(Perfect):
    """Thread-safe simulator device tracking wire frames, link loss and outstanding count."""

    def __init__(
        self,
        names: Mapping[int, str],
        req_len: Mapping[int, int],
        field_name: str,
        *,
        reply_delay_ns: int = 2 * NS,
    ) -> None:
        super().__init__()
        self._lock = threading.RLock()
        self._names = dict(names)
        self._req_len = dict(req_len)
        self.field_name = field_name
        self.reply_delay_ns = reply_delay_ns
        self._rx = bytearray()
        self.commands: list[str] = []
        self.wire_frames: list[bytes] = []
        self.frame_times_ns: list[int] = []
        self.wire_wall_ns: list[int] = []
        self.drop_all = False
        self.drop_cmd = ""
        self.drop_measure_from: int | None = None
        self.link_lost = False
        self.outstanding = 0
        self.max_outstanding = 0
        self.lamp_on = True

    def set_drop_all(self, flag: bool) -> None:
        with self._lock:
            self.drop_all = flag
            self.discard()
            self.outstanding = 0

    def check(self, now_ns: int) -> None:
        with self._lock:
            if self.link_lost:
                raise ConnectionError("simulated cable pulled")

    def disconnect(self) -> None:
        with self._lock:
            self._rx.clear()
            self.outstanding = 0
            super().disconnect()

    def consume(self, data: bytes, now_ns: int, ready_ns: int = 0) -> None:
        with self._lock:
            self._rx.extend(data)
            guard = 0
            while self._rx and guard < 1024:
                guard += 1
                code = self._rx[0]
                if code not in self._req_len:
                    self._rx.clear()
                    return
                need = self._req_len[code]
                if len(self._rx) < need:
                    return
                frame = bytes(self._rx[:need])
                del self._rx[:need]
                self._handle_frame(frame, now_ns)

    def _handle_frame(self, frame: bytes, now_ns: int) -> None:
        code = frame[0]
        name = self._names[code]
        self.commands.append(name)
        self.wire_frames.append(frame)
        self.frame_times_ns.append(now_ns)
        self.wire_wall_ns.append(time.perf_counter_ns())
        if self.drop_all or name == self.drop_cmd:
            return
        self.outstanding += 1
        self.max_outstanding = max(self.max_outstanding, self.outstanding)
        if self._drop_extra(name):
            return
        value, status = self._compute(name, frame)
        reply = bytes([code]) + struct.pack(">f", float(value)) + bytes([status])
        self.add_response(reply, now_ns + self.reply_delay_ns)

    def _drop_extra(self, _name: str) -> bool:
        return False

    def _compute(self, name: str, frame: bytes) -> tuple[float, int]:
        raise NotImplementedError

    def produce(self, size: int, now_ns: int) -> Any:
        with self._lock:
            if self.drop_all:
                return None
            return super().produce(size, now_ns)

    def note_reply_read(self) -> None:
        with self._lock:
            self.outstanding = max(0, self.outstanding - 1)


class ThermostatSim(WireSimBase):
    def __init__(self, *, osc_amp: float = 0.0, start_target: float = 25.0) -> None:
        super().__init__(TH_CODES, TH_REQ_LEN, "temp")
        self.target_c = start_target
        self.osc_amp = osc_amp
        self.heater_on = False
        self.read_count = 0
        self.set_count = 0

    def _compute(self, name: str, frame: bytes) -> tuple[float, int]:
        if name == "set_t":
            self.target_c = float(int.from_bytes(frame[1:3], "big"))
            self.heater_on = True
            self.set_count += 1
        elif name == "read_t":
            self.read_count += 1
        elif name == "lamp_off":
            self.lamp_on = False
            self.heater_on = False
        val = self.target_c
        if self.osc_amp > 0 and name != "lamp_off":
            val = self.target_c + self.osc_amp * (1.0 if self.read_count % 2 == 0 else -1.0)
        return float(val), 0

    def produce(self, size: int, now_ns: int) -> Any:
        chunk = super().produce(size, now_ns)
        if chunk is not None and chunk.frame_complete:
            self.note_reply_read()
        return chunk


class PhotometerSim(WireSimBase):
    def __init__(self, *, bath_temp_c: float = 30.0) -> None:
        super().__init__(PH_CODES, PH_REQ_LEN, "a")
        self.bath_temp_c = bath_temp_c
        self.measure_count = 0
        self.start_count = 0

    def _drop_extra(self, name: str) -> bool:
        return (
            name == "measure"
            and self.drop_measure_from is not None
            and self.measure_count + 1 >= self.drop_measure_from
        )

    def _compute(self, name: str, frame: bytes) -> tuple[float, int]:
        if name == "start":
            self.start_count += 1
            self.lamp_on = True
        elif name == "lamp_off":
            self.lamp_on = False
        elif name == "measure":
            self.measure_count += 1
            if self.drop_measure_from is not None and self.measure_count >= self.drop_measure_from:
                return (0.0, 0)
        noise = 0.0
        if name in ("start", "measure") and self.lamp_on:
            noise = ((self.measure_count % 5) - 2) * 0.0002
            return model_absorbance(self.bath_temp_c) + noise, 0
        return 0.0, 0

    def produce(self, size: int, now_ns: int) -> Any:
        chunk = super().produce(size, now_ns)
        if chunk is not None and chunk.frame_complete:
            self.note_reply_read()
        return chunk


class VirtualClock:
    def __init__(self, start_ns: int = 1_000_000_000) -> None:
        self.now_ns = start_ns

    def monotonic_ns(self) -> int:
        return self.now_ns


class _VTimerHandle:
    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class VirtualTimer:
    def __init__(self, clock: VirtualClock) -> None:
        self.clock = clock
        self._seq = 0
        self._entries: list[tuple[int, int, Callable[[], None], _VTimerHandle]] = []

    def call_at(self, t_ns: int, cb: Callable[[], None]) -> TimerHandle:
        h = _VTimerHandle()
        self._seq += 1
        self._entries.append((t_ns, self._seq, cb, h))
        return h

    def advance_to(self, t_ns: int, max_calls: int = 100_000) -> None:
        calls = 0
        while True:
            due = [e for e in self._entries if not e[3].cancelled and e[0] <= t_ns]
            if not due:
                break
            entry = min(due, key=lambda item: (item[0], item[1]))
            self._entries.remove(entry)
            entry[3].cancelled = True
            self.clock.now_ns = max(self.clock.now_ns, entry[0])
            entry[2]()
            calls += 1
            if calls > max_calls:
                raise RuntimeError("virtual timer did not quiesce")
        self.clock.now_ns = max(self.clock.now_ns, t_ns)

    def pending_count(self) -> int:
        return sum(1 for e in self._entries if not e[3].cancelled)


class SimTx:
    def __init__(self, tx_id: int, session_id: str) -> None:
        self.tx_id = tx_id
        self.session_id = session_id
        self.status = TxStatus.QUEUED
        self.values: dict[str, Value] = {}
        self.sent_at_ns: int | None = None
        self.received_at_ns: int | None = None
        self.error = ""
        self._done = False
        self._cbs: list[Callable[[TransactionHandle], None]] = []

    @property
    def done(self) -> bool:
        return self._done

    def finish(self, status: TxStatus, values: dict[str, Value], error: str, now_ns: int) -> None:
        if self._done:
            return
        self._done = True
        self.status = status
        self.values = dict(values)
        self.error = error
        if status is not TxStatus.CANCELLED:
            self.received_at_ns = now_ns
        cbs, self._cbs = self._cbs, []
        for cb in cbs:
            cb(self)

    def on_done(self, cb: Callable[[TransactionHandle], None]) -> None:
        if self._done:
            cb(self)
        else:
            self._cbs.append(cb)

    def cancel(self) -> None:
        if not self._done:
            self.finish(TxStatus.CANCELLED, {}, "cancelled", 0)


class VirtualSimHandle:
    """Async virtual-time SessionHandle over a real Device and real wire frames."""

    def __init__(
        self,
        session_id: str,
        protocol: Protocol,
        device: WireSimBase,
        clock: VirtualClock,
        timer: VirtualTimer,
    ) -> None:
        self.session_id = session_id
        self._protocol = protocol
        self.device = device
        self.clock = clock
        self.timer = timer
        self.link_state = "open"
        self.released = False
        self.reconnect_calls = 0
        self.sent_order: list[str] = []
        self.wire_events: list[tuple[int, str, bytes]] = []
        self.cancelled_ids: list[int] = []
        self.txs: list[SimTx] = []
        self._tx_seq = 0
        self._state_listeners: list[Callable[[str], None]] = []

    def protocol(self) -> object:
        return self._protocol

    def subscribe_state(self, listener: Callable[[str], None]) -> Callable[[], None]:
        self._state_listeners.append(listener)

        def _unsub() -> None:
            if listener in self._state_listeners:
                self._state_listeners.remove(listener)

        return _unsub

    def set_link_state(self, state: str) -> None:
        prev = self.link_state
        self.link_state = state
        if state in ("reconnecting", "failed", "stuck", "closed"):
            for tx in list(self.txs):
                if not tx.done:
                    tx.finish(TxStatus.ERROR, {}, "disconnected", self.clock.now_ns)
        if state != prev or state == "open":
            for cb in list(self._state_listeners):
                cb(state)

    def reconnect(self) -> bool:
        self.reconnect_calls += 1
        try:
            self.device.check(self.clock.now_ns)
        except ConnectionError:
            self.set_link_state("failed")
            return False
        self.device.discard()
        self.set_link_state("open")
        return True

    def send(
        self,
        command_id: str,
        params: Mapping[str, Value],
        *,
        at_ns: int | None = None,
        timeout_ms: int | None = None,
        expect_response: bool = True,
        override: Overrides | None = None,
        snapshot: object | None = None,
    ) -> TransactionHandle:
        if self.released or self.link_state != "open":
            raise SessionStateError("channel.error.not_open")
        proto = snapshot if isinstance(snapshot, Protocol) else self._protocol
        resolved = resolve(proto, command_id)
        if resolved.issues:
            raise ValueError(resolved.issues[0].code)
        built = build_frame(resolved, params)
        if built.issues:
            raise ValueError(built.issues[0].code)
        self._tx_seq += 1
        tx = SimTx(self._tx_seq, self.session_id)
        self.txs.append(tx)
        budget_ms = timeout_ms if timeout_ms is not None else 500
        now = self.clock.now_ns
        wire_at = max(now, at_ns) if at_ns is not None else now
        self._schedule_exchange(tx, command_id, built.wire, wire_at, budget_ms, expect_response)
        return tx

    def _schedule_exchange(
        self,
        tx: SimTx,
        command_id: str,
        wire: bytes,
        wire_at: int,
        budget_ms: int,
        expect_response: bool,
    ) -> None:
        deadline_ns = wire_at + max(1, budget_ms) * NS
        poll_step = 500_000
        field_name = self.device.field_name

        def on_timeout() -> None:
            if not tx.done:
                tx.finish(TxStatus.TIMEOUT, {}, "timeout", self.clock.now_ns)

        def poll_reply() -> None:
            if tx.done:
                return
            now_ns = self.clock.now_ns
            if now_ns >= deadline_ns:
                on_timeout()
                return
            chunk = self.device.produce(64, now_ns)
            if chunk is not None and chunk.frame_complete and len(chunk.data) >= 6:
                raw = chunk.data
                vals: dict[str, Value] = {
                    field_name: struct.unpack(">f", bytes(raw[1:5]))[0],
                    "status": raw[5],
                }
                tx.finish(TxStatus.ANSWERED, vals, "", now_ns)
                return
            self.timer.call_at(min(deadline_ns, now_ns + poll_step), poll_reply)

        def deliver() -> None:
            if tx.done:
                return
            if self.link_state != "open":
                tx.finish(TxStatus.ERROR, {}, "disconnected", self.clock.now_ns)
                return
            try:
                self.device.check(self.clock.now_ns)
            except ConnectionError:
                tx.finish(TxStatus.ERROR, {}, "disconnected", self.clock.now_ns)
                return
            self.sent_order.append(command_id)
            self.wire_events.append((self.clock.now_ns, command_id, wire))
            tx.sent_at_ns = self.clock.now_ns
            self.device.consume(wire, self.clock.now_ns)
            if not expect_response:
                tx.finish(TxStatus.ANSWERED, {}, "", self.clock.now_ns)
                return
            self.timer.call_at(deadline_ns, on_timeout)
            self.timer.call_at(self.clock.now_ns + poll_step, poll_reply)

        self.timer.call_at(wire_at, deliver)

    def release(self) -> None:
        if self.released:
            return
        self.released = True
        for tx in list(self.txs):
            if not tx.done:
                tx.cancel()


class VirtualRig:
    def __init__(self, start_ns: int = 1_000_000_000) -> None:
        self.clock = VirtualClock(start_ns)
        self.timer = VirtualTimer(self.clock)
        self.handles: list[VirtualSimHandle] = []

    def add_handle(
        self, session_id: str, protocol: Protocol, device: WireSimBase
    ) -> VirtualSimHandle:
        h = VirtualSimHandle(session_id, protocol, device, self.clock, self.timer)
        self.handles.append(h)
        return h

    def advance_to(self, t_ns: int) -> None:
        self.timer.advance_to(t_ns)

    def advance_ms(self, ms: float) -> None:
        self.advance_to(self.clock.now_ns + int(ms * NS))

    def pump_until(
        self, predicate: Callable[[], bool], *, timeout_ms: float = 10_000, step_ms: float = 1.0
    ) -> bool:
        end = self.clock.now_ns + int(timeout_ms * NS)
        while self.clock.now_ns <= end:
            self.timer.advance_to(self.clock.now_ns)
            if predicate():
                return True
            if self.clock.now_ns >= end:
                break
            self.advance_to(min(end, self.clock.now_ns + int(step_ms * NS)))
        self.timer.advance_to(self.clock.now_ns)
        return predicate()

    def close(self) -> None:
        for h in self.handles:
            h.release()


class _ServerLoop:
    def __init__(self, server: Server) -> None:
        self._server = server
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="w28-sim-tcp", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._server.poll(0.01)
            except Exception:
                if self._stop.is_set():
                    return
                time.sleep(0.005)

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=3.0)


class TcpSimRig:
    """Real ChannelSession + worker + TCP backend + simulator TCP server."""

    def __init__(
        self,
        device: WireSimBase,
        protocol: Protocol,
        session_id: str,
        *,
        owner: str = "w28-exp",
        reconnect_initial_ms: float = 40.0,
    ) -> None:
        self.device = device
        self.protocol = protocol
        self.session_id = session_id
        self.clock = PerfCounterClock()
        self._server_cm = tcp_server(device, faults=Faults())
        self.server = self._server_cm.__enter__()
        self._loop = _ServerLoop(self.server)
        self._loop.start()
        self._closed = False
        init_ns = int(reconnect_initial_ms * NS)

        def factory(delivery: SessionDelivery) -> ChannelWorker:
            return ChannelWorker(
                lambda: TcpClientBackend(
                    TcpSettings(port=self.server.port, host=LOCAL_HOST),
                    platform=sys.platform,
                ),
                delivery,
                self.clock,
                read_quantum_s=0.002,
                reconnect=ReconnectPolicy(
                    initial_delay_ns=init_ns,
                    max_delay_ns=init_ns * 4,
                ),
            )

        self.session = ChannelSession(session_id, factory, self.clock)
        self.handle = ChannelSessionHandle(self.session, owner, protocol)

    def open(self, timeout_s: float = 5.0) -> None:
        self.session.open()
        ok = self.pump_until(lambda: self.session.state.value == "open", timeout_s=timeout_s)
        if not ok:
            raise TimeoutError(f"session {self.session_id} failed to open")

    def pump(self) -> None:
        self.session.drain_control()
        self.session.drain_bulk(self.clock.monotonic_ns(), force=True)

    def pump_until(self, predicate: Callable[[], bool], timeout_s: float = 5.0) -> bool:
        deadline = time.perf_counter() + timeout_s
        while time.perf_counter() < deadline:
            self.pump()
            if predicate():
                return True
            time.sleep(0.002)
        self.pump()
        return predicate()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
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
            self.pump()
            if self.session.state.value in ("closed", "failed", "stuck"):
                break
            time.sleep(0.01)
        self.pump()
        self._loop.stop()
        self._server_cm.__exit__(None, None, None)


class MainTimer:
    """Timer port driven synchronously from the test thread with real Clock."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self._seq = 0
        self._items: dict[int, tuple[int, Callable[[], None]]] = {}

    def call_at(self, t_ns: int, cb: Callable[[], None]) -> TimerHandle:
        self._seq += 1
        self._items[self._seq] = (t_ns, cb)
        return _MainTimerHandle(self, self._seq)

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

    def pending(self) -> int:
        return len(self._items)


class _MainTimerHandle:
    def __init__(self, owner: MainTimer, key: int) -> None:
        self._owner = owner
        self._key = key

    def cancel(self) -> None:
        self._owner.cancel(self._key)


def load_experiment(tree: dict[str, Any]) -> ExperimentDocument:
    return ExperimentCodec(_load_module).validate(tree).experiment


def base_tree(exp_id: str) -> dict[str, Any]:
    return {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": exp_id,
        "name": exp_id,
        "fault_policy": {
            "on_step_error": "hold",
            "on_disconnect": "hold",
            "reconnect_wait_ms": 2000,
            "hold_timeout_ms": 30000,
            "on_hold_timeout": "stop",
        },
    }


def t2_tree(hold_timeout_ms: int = 5000) -> dict[str, Any]:
    tree = base_tree("w28_t2")
    tree["roles"] = [
        {
            "id": "th",
            "protocol": {"id": TH_PROTOCOL_ID},
            "response_timeout_ms": 100,
            "cleanup": {
                "stage": 1,
                "deadline_ms": 500,
                "steps": [
                    {
                        "id": "c_lamp_off",
                        "kind": "send",
                        "send": {"role": "th", "command": "lamp_off", "timeout_ms": 200},
                    }
                ],
            },
        }
    ]
    tree["series"] = [
        {"id": "t_series", "source": {"role": "th", "command": "read_t", "field": "temp"}}
    ]
    tree["monitors"] = [
        {
            "id": "m_t",
            "send": {"role": "th", "command": "read_t", "timeout_ms": 80},
            "period_ms": 20,
            "during_pause": True,
            "max_misses": 20,
        }
    ]
    tree["fault_policy"]["hold_timeout_ms"] = hold_timeout_ms
    tree["program"] = [
        {
            "id": "settle1",
            "kind": "settle",
            "value": "t_series",
            "mode": "within",
            "target": "25.0",
            "tolerance": 0.1,
            "hold_ms": 40,
            "timeout_ms": 200,
            "min_samples": 2,
            "max_gap_ms": 80,
        }
    ]
    return tree


def t3_tree(parallel_timeout_ms: int = 1500, measure_timeout_ms: int = 400) -> dict[str, Any]:
    tree = base_tree("w28_t3")
    tree["roles"] = [
        {
            "id": "th",
            "protocol": {"id": TH_PROTOCOL_ID},
            "response_timeout_ms": 200,
            "cleanup": {
                "stage": 1,
                "deadline_ms": 1000,
                "steps": [
                    {
                        "id": "c_th_off",
                        "kind": "send",
                        "send": {"role": "th", "command": "lamp_off", "timeout_ms": 300},
                    }
                ],
            },
        },
        {
            "id": "ph",
            "protocol": {"id": PH_PROTOCOL_ID},
            "response_timeout_ms": measure_timeout_ms,
            "cleanup": {
                "stage": 1,
                "deadline_ms": 1000,
                "steps": [
                    {
                        "id": "c_ph_off",
                        "kind": "send",
                        "send": {"role": "ph", "command": "lamp_off", "timeout_ms": 300},
                    }
                ],
            },
        },
    ]
    tree["series"] = [
        {"id": "a_series", "source": {"role": "ph", "command": "measure", "field": "a"}}
    ]
    tree["monitors"] = [
        {
            "id": "m_th",
            "send": {"role": "th", "command": "read_t", "timeout_ms": 200},
            "period_ms": 50,
            "during_pause": True,
            "max_misses": 20,
        }
    ]
    tree["program"] = [
        {
            "id": "warm",
            "kind": "send",
            "send": {"role": "ph", "command": "start", "timeout_ms": 300},
        },
        {
            "id": "par1",
            "kind": "parallel",
            "join": "all",
            "timeout_ms": parallel_timeout_ms,
            "branches": [
                {
                    "id": "b_ph",
                    "steps": [
                        {
                            "id": "meas",
                            "kind": "send",
                            "send": {
                                "role": "ph",
                                "command": "measure",
                                "timeout_ms": measure_timeout_ms,
                            },
                        },
                        {"id": "rec_row", "kind": "record", "series": ["a_series"]},
                    ],
                },
                {
                    "id": "b_th",
                    "steps": [
                        {
                            "id": "th_set",
                            "kind": "send",
                            "send": {
                                "role": "th",
                                "command": "set_t",
                                "params": {"target": 30},
                                "timeout_ms": 200,
                            },
                        }
                    ],
                },
            ],
        },
    ]
    return tree


def t4_tree(hold_timeout_ms: int = 400) -> dict[str, Any]:
    tree = base_tree("w28_t4")
    tree["fault_policy"]["reconnect_wait_ms"] = 100
    tree["fault_policy"]["hold_timeout_ms"] = hold_timeout_ms
    tree["roles"] = [
        {
            "id": "th",
            "protocol": {"id": TH_PROTOCOL_ID},
            "response_timeout_ms": 100,
            "cleanup": {
                "stage": 1,
                "deadline_ms": 300,
                "steps": [
                    {
                        "id": "c_th_off",
                        "kind": "send",
                        "send": {"role": "th", "command": "lamp_off", "timeout_ms": 150},
                    }
                ],
            },
        },
        {
            "id": "ph",
            "protocol": {"id": PH_PROTOCOL_ID},
            "response_timeout_ms": 300,
            "cleanup": {
                "stage": 1,
                "deadline_ms": 200,
                "steps": [
                    {
                        "id": "c_ph_off",
                        "kind": "send",
                        "send": {"role": "ph", "command": "lamp_off", "timeout_ms": 150},
                    }
                ],
            },
        },
    ]
    tree["program"] = [
        {
            "id": "m_ph",
            "kind": "send",
            "send": {"role": "ph", "command": "measure", "timeout_ms": 300},
        }
    ]
    return tree


def t5_tree(th_deadline_ms: int = 300) -> dict[str, Any]:
    tree = base_tree("w28_t5")
    tree["roles"] = [
        {
            "id": "th",
            "protocol": {"id": TH_PROTOCOL_ID},
            "response_timeout_ms": 100,
            "cleanup": {
                "stage": 1,
                "deadline_ms": th_deadline_ms,
                "steps": [
                    {
                        "id": "c_th_off",
                        "kind": "send",
                        "send": {"role": "th", "command": "lamp_off", "timeout_ms": th_deadline_ms},
                    }
                ],
            },
        },
        {
            "id": "ph",
            "protocol": {"id": PH_PROTOCOL_ID},
            "response_timeout_ms": 100,
            "cleanup": {
                "stage": 1,
                "deadline_ms": th_deadline_ms,
                "steps": [
                    {
                        "id": "c_ph_off",
                        "kind": "send",
                        "send": {"role": "ph", "command": "lamp_off", "timeout_ms": 200},
                    }
                ],
            },
        },
    ]
    tree["program"] = [
        {
            "id": "th_heat",
            "kind": "send",
            "send": {"role": "th", "command": "set_t", "params": {"target": 30}, "timeout_ms": 100},
        },
        {
            "id": "ph_start",
            "kind": "send",
            "send": {"role": "ph", "command": "start", "timeout_ms": 100},
        },
    ]
    return tree


def t7_tree(count: int = 300) -> dict[str, Any]:
    tree = base_tree("w28_t7")
    tree["roles"] = [{"id": "th", "protocol": {"id": TH_PROTOCOL_ID}, "response_timeout_ms": 200}]
    tree["series"] = [
        {"id": "t_series", "source": {"role": "th", "command": "read_t", "field": "temp"}}
    ]
    tree["monitors"] = [
        {
            "id": "m_t",
            "send": {"role": "th", "command": "read_t", "timeout_ms": 150},
            "period_ms": 250,
            "during_pause": True,
            "max_misses": 20,
        }
    ]
    tree["program"] = [
        {
            "id": "loop1",
            "kind": "loop",
            "count": count,
            "period_ms": 1000,
            "on_overrun": "skip",
            "steps": [
                {
                    "id": "loop_set",
                    "kind": "send",
                    "send": {
                        "role": "th",
                        "command": "set_t",
                        "params": {"target": 26},
                        "timeout_ms": 200,
                    },
                },
                {"id": "loop_rec", "kind": "record", "series": ["t_series"]},
            ],
        }
    ]
    return tree


def t9_tree(measure_timeout_ms: int = 600) -> dict[str, Any]:
    tree = base_tree("w28_t9")
    tree["roles"] = [
        {
            "id": "ph",
            "protocol": {"id": PH_PROTOCOL_ID},
            "response_timeout_ms": measure_timeout_ms,
            "cleanup": {
                "stage": 1,
                "deadline_ms": 1000,
                "steps": [
                    {
                        "id": "c_ph_off",
                        "kind": "send",
                        "send": {"role": "ph", "command": "lamp_off", "timeout_ms": 400},
                    }
                ],
            },
        }
    ]
    tree["series"] = [
        {"id": "a_series", "source": {"role": "ph", "command": "measure", "field": "a"}}
    ]
    tree["program"] = [
        {
            "id": "s_start",
            "kind": "send",
            "send": {"role": "ph", "command": "start", "timeout_ms": 300},
        },
        {
            "id": "s_meas",
            "kind": "send",
            "send": {"role": "ph", "command": "measure", "timeout_ms": measure_timeout_ms},
        },
        {"id": "s_rec", "kind": "record", "series": ["a_series"]},
    ]
    return tree


def emergency_tree() -> dict[str, Any]:
    tree = base_tree("w28_emergency")
    for rid, pid in (("th", TH_PROTOCOL_ID), ("ph", PH_PROTOCOL_ID)):
        cmd = "lamp_off"
        tree.setdefault("roles", []).append(
            {
                "id": rid,
                "protocol": {"id": pid},
                "response_timeout_ms": 500,
                "cleanup": {
                    "stage": 1,
                    "deadline_ms": 1000,
                    "steps": [
                        {
                            "id": f"c_{rid}_off",
                            "kind": "send",
                            "send": {"role": rid, "command": cmd, "timeout_ms": 400},
                        }
                    ],
                },
            }
        )
    tree["program"] = [
        {
            "id": "par_em",
            "kind": "parallel",
            "join": "all",
            "timeout_ms": 2000,
            "branches": [
                {
                    "id": "eb_th",
                    "steps": [
                        {
                            "id": "e_th",
                            "kind": "send",
                            "send": {"role": "th", "command": "read_t", "timeout_ms": 1500},
                        }
                    ],
                },
                {
                    "id": "eb_ph",
                    "steps": [
                        {
                            "id": "e_ph",
                            "kind": "send",
                            "send": {"role": "ph", "command": "measure", "timeout_ms": 1500},
                        }
                    ],
                },
            ],
        }
    ]
    return tree
