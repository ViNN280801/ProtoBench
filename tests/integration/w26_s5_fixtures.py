"""One-role S5 simulated spectrophotometer protocol, device, and session fixtures.

Self-contained for W26: import with ``PYTHONPATH=<root>/src:<root>/tests``.
"""

from __future__ import annotations

import importlib
import sys
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal

import shiboken6
from PySide6.QtCore import QObject

from protobench.application.frame_engine import build_frame
from protobench.application.ports import SessionHandle, TransactionHandle
from protobench.application.programs import ChannelSessionHandle, PerfCounterClock
from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.session import ChannelSession
from protobench.domain.expr import Value
from protobench.domain.model.protocol import Overrides, Protocol
from protobench.domain.network import TcpSettings
from protobench.domain.resolve.resolver import resolve
from protobench.domain.simulator import Scheduler
from protobench.domain.simulator.device import Device, Faults, Perfect
from protobench.domain.transport import TxStatus
from protobench.infrastructure.formats import Codec, ExperimentCodec
from protobench.infrastructure.formats.files import Files
from protobench.infrastructure.simulator_net import Server, tcp_server
from protobench.infrastructure.transports.loopback import LoopbackBackend
from protobench.infrastructure.transports.tcp.backend import TcpClientBackend
from protobench.infrastructure.transports.worker import ChannelWorker
from protobench.presentation.connection.session_pump import QtSessionPump

ROLE_ID = "meter"
SESSION_ID = "sess_spectro"
COMMAND_IDS = ("power", "set_wl", "start", "read", "lamp_off")
_CODE_TO_NAME = {0x10: "power", 0x11: "set_wl", 0x12: "start", 0x20: "read", 0x13: "lamp_off"}
_NAME_TO_CODE = {v: k for k, v in _CODE_TO_NAME.items()}
_REQ_LEN = {0x10: 2, 0x11: 3, 0x12: 1, 0x20: 1, 0x13: 1}


def _load(name: str) -> Any:
    return importlib.import_module(name)


def protocol_tree() -> dict[str, Any]:
    def response() -> dict[str, Any]:
        return {
            "match": {"mode": "echo"},
            "layout": {
                "blocks": [
                    {"id": "rc", "kind": "code"},
                    {"id": "reading", "kind": "field", "type": "u16"},
                    {"id": "status", "kind": "field", "type": "u8"},
                ]
            },
        }

    return {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "protocol": {"id": "spectro_demo", "name": "Spectrophotometer demo"},
        "defaults": {
            "layout": {
                "blocks": [
                    {"id": "cmd", "kind": "code"},
                    {"id": "body", "kind": "payload"},
                ]
            },
            "receive": {"mode": "fixed", "size": 4},
            "timing": {"response_timeout_ms": 2000, "retries": 0},
        },
        "commands": [
            {
                "id": "power",
                "name": "Power lamp",
                "code": "10",
                "params": [{"id": "on", "type": "u8", "default": 1}],
                "payload": [{"id": "on_b", "kind": "field", "param": "on", "type": "u8"}],
                "response": response(),
            },
            {
                "id": "set_wl",
                "name": "Set wavelength",
                "code": "11",
                "params": [{"id": "wl", "type": "u16", "default": 540}],
                "payload": [{"id": "wl_b", "kind": "field", "param": "wl", "type": "u16"}],
                "response": response(),
            },
            {"id": "start", "name": "Start measurement", "code": "12", "response": response()},
            {"id": "read", "name": "Read intensity", "code": "20", "response": response()},
            {"id": "lamp_off", "name": "Lamp off", "code": "13", "response": response()},
        ],
    }


def load_protocol() -> Protocol:
    return Codec(_load).validate(protocol_tree()).protocol


def _byteorder(proto: Protocol) -> Literal["little", "big"]:
    resolved = resolve(proto, "read")
    bo = resolved.settings.byte_order
    val = getattr(bo, "value", bo)
    return "little" if val == "little" else "big"


class SpectroSimDevice(Perfect):
    """Spectrophotometer simulator device with lamp, wavelength, read stream and faults."""

    def __init__(
        self, byteorder: Literal["little", "big"] = "big", *, reply_delay_ns: int = 2_000_000
    ) -> None:
        super().__init__()
        self.byteorder: Literal["little", "big"] = byteorder
        self.reply_delay_ns = reply_delay_ns
        self.power_on = False
        self.wavelength_nm = 540
        self.running = False
        self.read_count = 0
        self.command_log: list[str] = []
        self.wire_requests: list[bytes] = []
        self.drop_reads_from: int | None = None
        self.drop_cleanup_reply = False
        self._rx = bytearray()

    def disconnect(self) -> None:
        self._rx.clear()
        super().disconnect()

    def reset(self) -> None:
        super().reset()
        self._rx.clear()

    def consume(self, data: bytes, now_ns: int, ready_ns: int = 0) -> None:
        self._rx.extend(data)
        while self._rx and self._rx[0] in _REQ_LEN:
            need = _REQ_LEN[self._rx[0]]
            if len(self._rx) < need:
                return
            frame = bytes(self._rx[:need])
            del self._rx[:need]
            self._handle(frame, now_ns, ready_ns)

    def _handle(self, frame: bytes, now_ns: int, ready_ns: int) -> None:
        code = frame[0]
        name = _CODE_TO_NAME[code]
        self.command_log.append(name)
        self.wire_requests.append(frame)
        status = 0
        value = 0
        if name == "power":
            self.power_on = bool(frame[1])
            value = int(self.power_on)
        elif name == "set_wl":
            self.wavelength_nm = int.from_bytes(frame[1:3], self.byteorder)
            value = self.wavelength_nm
        elif name == "start":
            self.running = True
            value = 1
        elif name == "read":
            self.read_count += 1
            if self.drop_reads_from is not None and self.read_count >= self.drop_reads_from:
                return  # dropped response -> real timeout path
            if not (self.power_on and self.running):
                status = 1
            value = (self.wavelength_nm + self.read_count) % 65000
        elif name == "lamp_off":
            self.power_on = False
            self.running = False
            value = 0
            if self.drop_cleanup_reply:
                return
        reply = bytes([code]) + value.to_bytes(2, self.byteorder, signed=False) + bytes([status])
        self.add_response(reply, ready_ns + self.reply_delay_ns)


class _DirectTx:
    def __init__(self, tx_id: int, status: TxStatus, values: Mapping[str, Value]) -> None:
        self.tx_id = tx_id
        self.status = status
        self.values = dict(values)
        self._callbacks: list[Callable[[TransactionHandle], None]] = []
        self._cancelled = False

    def on_done(self, cb: Callable[[TransactionHandle], None]) -> None:
        if self.status in (TxStatus.ANSWERED, TxStatus.TIMEOUT, TxStatus.ERROR, TxStatus.CANCELLED):
            cb(self)
        else:
            self._callbacks.append(cb)

    def cancel(self) -> None:
        self._cancelled = True
        if self.status not in (TxStatus.ANSWERED, TxStatus.TIMEOUT, TxStatus.ERROR):
            self.status = TxStatus.CANCELLED
            for cb in self._callbacks:
                cb(self)
            self._callbacks.clear()


class DirectSimulatorHandle(SessionHandle):
    """SessionHandle over LoopbackBackend for deterministic virtual-time runs."""

    def __init__(self, session_id: str, protocol: Protocol, device: SpectroSimDevice) -> None:
        self.session_id = session_id
        self._protocol = protocol
        self._device = device
        self._scheduler = Scheduler()
        self._backend = LoopbackBackend(device, self._scheduler, Faults())
        self._backend.open()
        self._tx_seq = 0
        self.read_at_ns: list[int | None] = []
        self.sent_order: list[str] = []

    def protocol(self) -> object:
        return self._protocol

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
        self._tx_seq += 1
        proto = snapshot if isinstance(snapshot, Protocol) else self._protocol
        self.sent_order.append(command_id)
        if command_id == "read":
            self.read_at_ns.append(at_ns)
        resolved = resolve(proto, command_id)
        built = build_frame(resolved, params)
        budget_ms = timeout_ms or 2000
        self._backend.write(built.wire, timeout_s=budget_ms / 1000.0)
        if not expect_response:
            return _DirectTx(self._tx_seq, TxStatus.SENT, {})
        buf = bytearray()
        # Read one complete 4-byte reply frame from the simulator link (or timeout).
        deadline = self._scheduler.monotonic_ns() + budget_ms * 1_000_000
        _ = deadline
        chunk = self._backend.read(64, timeout_s=budget_ms / 1000.0)
        if chunk is None:
            return _DirectTx(self._tx_seq, TxStatus.TIMEOUT, {})
        buf.extend(chunk.data)
        order = _byteorder(proto)
        val = int.from_bytes(bytes(buf[1:3]), order)
        st = buf[3]
        return _DirectTx(self._tx_seq, TxStatus.ANSWERED, {"reading": val, "status": st})

    def release(self) -> None:
        self._backend.close()


def s5_experiment_tree(
    *,
    count: int = 600,
    period_ms: int | None = 1000,
    read_on_error: str = "skip",
    default_on_error: str = "hold",
    timeout_ms: int = 2000,
) -> dict[str, Any]:
    loop: dict[str, Any] = {
        "id": "s_loop",
        "kind": "loop",
        "count": count,
        "on_overrun": "shift",
        "steps": [
            {
                "id": "s_read",
                "kind": "send",
                "on_error": read_on_error,
                "send": {"role": ROLE_ID, "command": "read", "timeout_ms": timeout_ms},
            },
            {
                "id": "s_rec",
                "kind": "record",
                "series": ["i_series"],
            },
        ],
    }
    if period_ms is not None:
        loop["period_ms"] = period_ms
    return {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "s5_program",
        "name": "S5 lamp and wavelength measurement",
        "description": "Power on, set wavelength, start, read for 10 min",
        "roles": [
            {
                "id": ROLE_ID,
                "protocol": {"id": "spectro_demo", "version": "1.0"},
                "response_timeout_ms": timeout_ms,
                "cleanup": {
                    "stage": 1,
                    "deadline_ms": 5000,
                    "steps": [
                        {
                            "id": "c_lamp_off",
                            "kind": "send",
                            "send": {"role": ROLE_ID, "command": "lamp_off"},
                        },
                        {"id": "c_wait", "kind": "wait", "duration_ms": 5},
                        {"id": "c_log", "kind": "log", "message": "lamp off cleanup"},
                    ],
                },
            }
        ],
        "variables": [{"id": "target_wl", "type": "float", "initial": 540.0, "unit": "nm"}],
        "series": [
            {
                "id": "i_series",
                "source": {"role": ROLE_ID, "command": "read", "field": "reading"},
            }
        ],
        "fault_policy": {
            "on_step_error": default_on_error,
            "hold_timeout_ms": 30000,
            "on_hold_timeout": "stop",
        },
        "program": [
            {
                "id": "s_power",
                "kind": "send",
                "send": {
                    "role": ROLE_ID,
                    "command": "power",
                    "params": {"on": 1},
                    "timeout_ms": timeout_ms,
                },
            },
            {
                "id": "s_set_wl",
                "kind": "send",
                "send": {
                    "role": ROLE_ID,
                    "command": "set_wl",
                    "params": {"wl": 540},
                    "timeout_ms": timeout_ms,
                },
            },
            {
                "id": "s_start",
                "kind": "send",
                "send": {"role": ROLE_ID, "command": "start", "timeout_ms": timeout_ms},
            },
            loop,
        ],
    }


def save_s5_file(path: Path, tree: dict[str, Any]) -> Files:
    codec = ExperimentCodec(_load)
    files = Files(codec, "0.1.0.0")
    files.save(codec.validate(tree), path)
    return files


class ServerLoop:
    """Runs simulator ``Server.poll`` on a background I/O loop thread."""

    def __init__(self, server: Server) -> None:
        self._server = server
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="w26-sim-server", daemon=True)

    def __enter__(self) -> ServerLoop:
        self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._server.poll(0.01)
            except Exception:
                if self._stop.is_set():
                    return
                time.sleep(0.005)

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)


class RealTcpSessionRig:
    """Real ``ChannelSession`` + worker + TCP backend + QtSessionPump + TCP simulator."""

    def __init__(
        self, device: Device, protocol: Protocol, qt_parent: QObject | None = None
    ) -> None:
        self.device = device
        self.protocol = protocol
        self._server_cm = tcp_server(device, faults=Faults())
        self.server = self._server_cm.__enter__()
        self._loop = ServerLoop(self.server)
        self._loop.__enter__()
        self.clock = PerfCounterClock()
        session_id = SESSION_ID

        def factory(delivery: SessionDelivery) -> ChannelWorker:
            return ChannelWorker(
                lambda: TcpClientBackend(TcpSettings(port=self.server.port), platform=sys.platform),
                delivery,
                PerfCounterClock(),
                read_quantum_s=0.005,
            )

        self.session = ChannelSession(session_id, factory, self.clock)
        self.pump = QtSessionPump(self.session, self.clock, qt_parent)
        self.adapter = ChannelSessionHandle(self.session, "w26-s5", protocol)

    def open(self, timeout_s: float = 5.0) -> None:
        self.session.open()
        deadline = time.perf_counter() + timeout_s
        while self.session.state.value != "open" and time.perf_counter() < deadline:
            self.pump.drain_now()
            time.sleep(0.005)
        self.pump.drain_now()
        if self.session.state.value != "open":
            raise TimeoutError(f"simulated TCP session did not open: {self.session.state}")

    def close(self) -> None:
        try:
            self.adapter.release()
        except Exception:
            pass
        self.pump.shutdown()
        try:
            self.session.close()
        except Exception:
            pass
        deadline = time.perf_counter() + 2.0
        while time.perf_counter() < deadline:
            self.session.drain_control()
            if self.session.state.value in ("closed", "failed"):
                break
            time.sleep(0.01)
        shiboken6.delete(self.pump)
        self._loop.__exit__(None, None, None)
        self._server_cm.__exit__(None, None, None)

    def __enter__(self) -> RealTcpSessionRig:
        self.open()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def handle_for_session(
    session: ChannelSession, protocol: Protocol, owner: str = "w26"
) -> ChannelSessionHandle:
    return ChannelSessionHandle(session, owner, protocol)
