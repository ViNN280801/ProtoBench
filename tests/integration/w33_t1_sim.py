"""T1 / S9 simulator rig: shared thermal world, thermostat over TCP and photometer over Serial PTY.

Thermostat first-order bath model and photometer absorbance model follow ES 11.1 lines 1519-1523.
A time-scaled monotonic clock (``scale`` simulated ns per real ns) drives sessions, workers and the
program timer so the exact ES T1 ``hold_ms = 60_000`` (60 s simulated) window is preserved without
real 60 s sleeps. Device physics advances on wall-clock deltas multiplied by the same ``scale``.
"""

from __future__ import annotations

import importlib
import math
import struct
import sys
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from protobench import lazy
from protobench.application.alignment import samples_from_rows
from protobench.application.ports import TimerHandle
from protobench.application.programs import ChannelSessionHandle
from protobench.application.run_journal import (
    JournaledProgramService,
    RunJournalWriter,
    build_header,
)
from protobench.application.run_journal_recovery import read_journal
from protobench.application.series_store import SeriesStore
from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.session import ChannelSession
from protobench.domain.alignment import Sample
from protobench.domain.model.experiment import ExperimentDocument
from protobench.domain.network import TcpSettings
from protobench.domain.program.journal import RowRecord
from protobench.domain.program.runner import RunState
from protobench.domain.serial import SerialSettings
from protobench.domain.simulator.device import Faults, Perfect
from protobench.infrastructure.formats import Codec, ExperimentCodec
from protobench.infrastructure.formats.files import Files
from protobench.infrastructure.simulator_net import Server, pty_pair, tcp_server
from protobench.infrastructure.transports.serial.backend import PySerialBackend
from protobench.infrastructure.transports.tcp.backend import TcpClientBackend
from protobench.infrastructure.transports.worker import ChannelWorker

THERMOSTAT_ID = "thermostat"
PHOTOMETER_ID = "photometer"
DEFAULT_SETPOINTS: tuple[float, ...] = (25.0, 35.0, 45.0, 55.0, 65.0)
SETTLE_TOLERANCE_C = 0.1
SETTLE_HOLD_MS = 60_000
MODEL_NOISE_BOUND = 0.002
MODEL_T_NOISE = 0.004
REPLY_DELAY_NS = 1_000_000  # 1 ms real wall delay inside simulator link


def model_absorbance(t_c: float) -> float:
    """Photometer optical model A(T) of bath temperature T in Celsius (ES 11.1 line 1521)."""
    return 0.18 + 0.012 * t_c + 0.0001 * (t_c - 40.0) * (t_c - 40.0)


class ScaledClock:
    """Monotonic clock running ``scale`` times wall speed on one monotonic base (thread-safe)."""

    def __init__(self, scale: float = 150.0) -> None:
        self.scale = float(scale)
        self._wall0 = time.perf_counter_ns()
        self._mono0 = self._wall0

    def monotonic_ns(self) -> int:
        return int(self._mono0 + (time.perf_counter_ns() - self._wall0) * self.scale)


class SharedThermalWorld:
    """Shared bath temperature state touched by both the TCP thermostat and Serial photometer."""

    def __init__(
        self, time_scale: float = 150.0, start_c: float = 20.0, tau_sim_s: float = 2.5
    ) -> None:
        self.time_scale = float(time_scale)
        self.tau_sim_s = float(tau_sim_s)
        self.temp_c = float(start_c)
        self.setpoint_c = float(start_c)
        self.heater_enabled = True
        self.lamp_on = True
        self.lock = threading.RLock()
        self._last_wall_ns = time.perf_counter_ns()
        self._n = 0

    def _advance_locked(self) -> None:
        now = time.perf_counter_ns()
        dt_wall_s = max(0.0, (now - self._last_wall_ns) / 1e9)
        self._last_wall_ns = now
        if self.heater_enabled:
            dt_sim_s = dt_wall_s * self.time_scale
            self.temp_c = self.setpoint_c + (self.temp_c - self.setpoint_c) * math.exp(
                -dt_sim_s / self.tau_sim_s
            )

    def set_target(self, t_c: float) -> float:
        with self.lock:
            self._advance_locked()
            self.setpoint_c = float(t_c)
            self.heater_enabled = True
            return self.temp_c

    def safe_off(self) -> float:
        with self.lock:
            self._advance_locked()
            self.heater_enabled = False
            self.setpoint_c = self.temp_c
            return self.temp_c

    def read_temp(self) -> float:
        with self.lock:
            self._advance_locked()
            self._n += 1
            return self.temp_c + MODEL_T_NOISE * math.sin(self._n * 1.37)

    def measure_a(self) -> float:
        with self.lock:
            self._advance_locked()
            self._n += 1
            return model_absorbance(self.temp_c) + 0.0007 * math.sin(self._n * 2.11)


class ThermostatTcpDevice(Perfect):
    """Line-oriented 1-byte code (+1 byte u8 setpoint) simulator speaking f32 replies."""

    _REQ_LEN = {0x10: 2, 0x20: 1, 0x30: 1}
    _NAMES = {0x10: "set_t", 0x20: "read_t", 0x30: "off"}

    def __init__(self, world: SharedThermalWorld) -> None:
        super().__init__()
        self.world = world
        self._rx = bytearray()
        self.commands: list[str] = []
        self.lock = threading.RLock()

    def disconnect(self) -> None:
        with self.lock:
            self._rx.clear()
        super().disconnect()

    def reset(self) -> None:
        with self.lock:
            self._rx.clear()
        super().reset()

    def consume(self, data: bytes, now_ns: int, ready_ns: int = 0) -> None:
        with self.lock:
            self._rx.extend(data)
            while self._rx and self._rx[0] in self._REQ_LEN:
                need = self._REQ_LEN[self._rx[0]]
                if len(self._rx) < need:
                    return
                frame = bytes(self._rx[:need])
                del self._rx[:need]
                code = frame[0]
                self.commands.append(self._NAMES[code])
                if code == 0x10:
                    self.world.set_target(float(frame[1]))
                    val = self.world.read_temp()
                elif code == 0x20:
                    val = self.world.read_temp()
                else:
                    val = self.world.safe_off()
                reply = bytes([code]) + struct.pack(">f", float(val))
                self.add_response(reply, ready_ns + REPLY_DELAY_NS)


class PhotometerSerialDevice(Perfect):
    """Serial photometer simulator: 0x21 measure -> A(T), 0x13 lamp_off cleanup."""

    _REQ_LEN = {0x21: 1, 0x13: 1}
    _NAMES = {0x21: "measure", 0x13: "lamp_off"}

    def __init__(self, world: SharedThermalWorld) -> None:
        super().__init__()
        self.world = world
        self._rx = bytearray()
        self.commands: list[str] = []
        self.lock = threading.RLock()

    def disconnect(self) -> None:
        with self.lock:
            self._rx.clear()
        super().disconnect()

    def reset(self) -> None:
        with self.lock:
            self._rx.clear()
        super().reset()

    def consume(self, data: bytes, now_ns: int, ready_ns: int = 0) -> None:
        with self.lock:
            self._rx.extend(data)
            while self._rx and self._rx[0] in self._REQ_LEN:
                code = self._rx[0]
                del self._rx[0]
                self.commands.append(self._NAMES[code])
                if code == 0x21:
                    val = self.world.measure_a() if self.world.lamp_on else 0.0
                else:
                    self.world.lamp_on = False
                    val = 0.0
                reply = bytes([code]) + struct.pack(">f", float(val))
                self.add_response(reply, ready_ns + REPLY_DELAY_NS)


def _load(name: str) -> Any:
    return importlib.import_module(name)


def _resp(field: str) -> dict[str, Any]:
    return {
        "match": {"mode": "echo"},
        "layout": {
            "blocks": [
                {"id": "rc", "kind": "code"},
                {"id": field, "kind": "field", "type": "f32"},
            ]
        },
    }


def thermostat_protocol() -> Any:
    tree: dict[str, Any] = {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "protocol": {"id": "w33_thermostat", "name": "W33 TCP Thermostat"},
        "defaults": {
            "byte_order": "big",
            "layout": {
                "blocks": [
                    {"id": "cmd", "kind": "code"},
                    {"id": "body", "kind": "payload"},
                ]
            },
            "receive": {"mode": "fixed", "size": 5},
            "timing": {"response_timeout_ms": 15000, "retries": 0},
        },
        "commands": [
            {
                "id": "set_t",
                "name": "Set bath temperature",
                "code": "10",
                "params": [{"id": "setpoint", "type": "u8", "default": 25}],
                "payload": [{"id": "sp_b", "kind": "field", "param": "setpoint", "type": "u8"}],
                "response": _resp("t"),
            },
            {
                "id": "read_t",
                "name": "Read bath temperature",
                "code": "20",
                "response": _resp("t"),
            },
            {
                "id": "off",
                "name": "Heater safe off",
                "code": "30",
                "response": _resp("t"),
            },
        ],
    }
    return Codec(_load).validate(tree).protocol


def photometer_protocol() -> Any:
    tree: dict[str, Any] = {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "protocol": {"id": "w33_photometer", "name": "W33 Serial Photometer"},
        "defaults": {
            "byte_order": "big",
            "layout": {
                "blocks": [
                    {"id": "cmd", "kind": "code"},
                    {"id": "body", "kind": "payload"},
                ]
            },
            "receive": {"mode": "fixed", "size": 5},
            "timing": {"response_timeout_ms": 15000, "retries": 0},
        },
        "commands": [
            {
                "id": "measure",
                "name": "Measure absorbance",
                "code": "21",
                "response": _resp("a"),
            },
            {
                "id": "lamp_off",
                "name": "Photometer lamp off",
                "code": "13",
                "response": _resp("a"),
            },
        ],
    }
    return Codec(_load).validate(tree).protocol


def t1_experiment_tree(setpoints: tuple[float, ...] = DEFAULT_SETPOINTS) -> dict[str, Any]:
    program: list[dict[str, Any]] = []
    for i, sp in enumerate(setpoints, start=1):
        program.extend(
            [
                {
                    "id": f"s_set_{i}",
                    "kind": "send",
                    "send": {
                        "role": THERMOSTAT_ID,
                        "command": "set_t",
                        "params": {"setpoint": int(sp)},
                        "timeout_ms": 15000,
                    },
                },
                {
                    "id": f"s_settle_{i}",
                    "kind": "settle",
                    "value": "t_series",
                    "mode": "within",
                    "target": f"{sp:.1f}",
                    "tolerance": SETTLE_TOLERANCE_C,
                    "hold_ms": SETTLE_HOLD_MS,
                    "timeout_ms": 240000,
                    "sample": {
                        "role": THERMOSTAT_ID,
                        "command": "read_t",
                        "timeout_ms": 15000,
                    },
                    "period_ms": 1000,
                    "max_gap_ms": 15000,
                    "min_samples": 3,
                },
                {
                    "id": f"s_read_{i}",
                    "kind": "send",
                    "send": {"role": THERMOSTAT_ID, "command": "read_t", "timeout_ms": 15000},
                },
                {
                    "id": f"s_meas_{i}",
                    "kind": "send",
                    "send": {"role": PHOTOMETER_ID, "command": "measure", "timeout_ms": 15000},
                },
                {
                    "id": f"s_rec_{i}",
                    "kind": "record",
                    "series": ["t_series", "a_series"],
                },
            ]
        )
    return {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "t1_at_curve",
        "name": "T1 absorbance versus temperature",
        "description": "5 temperature steps, settle within 0.1 C for 60 s, measure, record",
        "roles": [
            {
                "id": THERMOSTAT_ID,
                "title": "Bath thermostat",
                "protocol": {"id": "w33_thermostat", "version": "1.0"},
                "response_timeout_ms": 15000,
                "cleanup": {
                    "stage": 1,
                    "deadline_ms": 60000,
                    "steps": [
                        {
                            "id": "c_th_off",
                            "kind": "send",
                            "send": {"role": THERMOSTAT_ID, "command": "off", "timeout_ms": 15000},
                        }
                    ],
                },
            },
            {
                "id": PHOTOMETER_ID,
                "title": "Bath photometer",
                "protocol": {"id": "w33_photometer", "version": "1.0"},
                "response_timeout_ms": 15000,
                "cleanup": {
                    "stage": 1,
                    "deadline_ms": 60000,
                    "steps": [
                        {
                            "id": "c_ph_lamp",
                            "kind": "send",
                            "send": {
                                "role": PHOTOMETER_ID,
                                "command": "lamp_off",
                                "timeout_ms": 15000,
                            },
                        }
                    ],
                },
            },
        ],
        "series": [
            {
                "id": "t_series",
                "title": "Bath temperature",
                "unit": "C",
                "source": {"role": THERMOSTAT_ID, "command": "read_t", "field": "t"},
            },
            {
                "id": "a_series",
                "title": "Absorbance",
                "unit": "AU",
                "source": {"role": PHOTOMETER_ID, "command": "measure", "field": "a"},
            },
        ],
        "fault_policy": {
            "on_step_error": "stop",
            "on_disconnect": "hold",
            "hold_timeout_ms": 30000,
        },
        "program": program,
    }


class _Handle:
    def __init__(self, owner: "_MainTimer", key: int) -> None:
        self._owner = owner
        self._key = key

    def cancel(self) -> None:
        self._owner.cancel(self._key)


class _MainTimer:
    def __init__(self, clock: ScaledClock) -> None:
        self._clock = clock
        self._seq = 0
        self._items: dict[int, tuple[int, Callable[[], None]]] = {}

    def call_at(self, t_ns: int, cb: Callable[[], None]) -> TimerHandle:
        self._seq += 1
        self._items[self._seq] = (int(t_ns), cb)
        return _Handle(self, self._seq)

    def cancel(self, key: int) -> None:
        self._items.pop(key, None)

    def run_due(self) -> int:
        count = 0
        while count < 500:
            now = self._clock.monotonic_ns()
            due = sorted((t, k) for k, (t, _cb) in self._items.items() if t <= now)
            if not due:
                break
            _t, key = due[0]
            item = self._items.pop(key, None)
            if item is not None:
                item[1]()
                count += 1
        return count


class _ServerLoop:
    def __init__(self, server: Server, name: str) -> None:
        self._server = server
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=3.0)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._server.poll(0.01)
            except Exception:
                if self._stop.is_set():
                    return
                time.sleep(0.002)


class _SessionRig:
    def __init__(
        self,
        sid: str,
        protocol: Any,
        factory: Callable[[SessionDelivery], ChannelWorker],
        clock: ScaledClock,
    ) -> None:
        self.sid = sid
        self.session = ChannelSession(sid, factory, clock)
        self.handle = ChannelSessionHandle(self.session, f"w33-{sid}", protocol)
        self.clock = clock

    def pump(self) -> None:
        self.session.drain_control()
        self.session.drain_bulk(self.clock.monotonic_ns(), force=True)

    def open(self) -> None:
        self.session.open()
        deadline = time.perf_counter() + 5.0
        while time.perf_counter() < deadline:
            self.pump()
            if self.session.state.value == "open":
                return
            time.sleep(0.002)
        raise AssertionError(f"session {self.sid} did not open: {self.session.state}")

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
            try:
                self.session.drain_control()
            except Exception:
                break
            if self.session.state.value in ("closed", "failed"):
                break
            time.sleep(0.003)


@dataclass(frozen=True, slots=True)
class T1RunResult:
    run_id: str
    document: ExperimentDocument
    rows: tuple[RowRecord, ...]
    t_samples: tuple[Sample, ...]
    a_samples: tuple[Sample, ...]
    simulated_run_s: float
    wall_elapsed_s: float
    outcome: str
    state_finished: bool
    journal_clean: bool
    verdicts: Mapping[str, str]
    wire_commands: Mapping[str, tuple[str, ...]]
    series_counts: Mapping[str, int]
    serial_port_path: str
    thermostat_session_id: str
    photometer_session_id: str


def run_t1_experiment(
    data_root: Path,
    run_id: str,
    *,
    setpoints: tuple[float, ...] = DEFAULT_SETPOINTS,
    scale: float = 150.0,
) -> T1RunResult:
    """Execute T1 via ExperimentCodec file load + ProgramService + W29 journal on TCP and Serial."""
    codec = ExperimentCodec(_load)
    tree = t1_experiment_tree(setpoints)
    # Save and load through W24 Files/ExperimentCodec (JSON on disk) so the run uses a loaded doc.
    exp_path = data_root / f"{run_id}_experiment.json"
    files = Files(codec, "0.1.0.0")
    files.save(codec.validate(tree), exp_path)
    doc = files.read(exp_path).experiment

    world = SharedThermalWorld(time_scale=scale)
    th_dev = ThermostatTcpDevice(world)
    ph_dev = PhotometerSerialDevice(world)
    clock = ScaledClock(scale)
    timer = _MainTimer(clock)

    with ExitStack() as stack:
        srv_tcp = stack.enter_context(tcp_server(th_dev, faults=Faults()))
        srv_pty = stack.enter_context(pty_pair(ph_dev, faults=Faults()))
        loop_tcp = _ServerLoop(srv_tcp, f"w33-tcp-sim-{run_id}")
        loop_pty = _ServerLoop(srv_pty, f"w33-pty-sim-{run_id}")
        loop_tcp.start()
        rigs: list[_SessionRig] = []

        def th_factory(delivery: SessionDelivery) -> ChannelWorker:
            return ChannelWorker(
                lambda: TcpClientBackend(
                    TcpSettings(port=srv_tcp.port, host="127.0.0.1"), platform=sys.platform
                ),
                delivery,
                clock,
                read_quantum_s=0.002,
            )

        def ph_factory(delivery: SessionDelivery) -> ChannelWorker:
            return ChannelWorker(
                lambda: PySerialBackend(
                    SerialSettings(
                        port=srv_pty.path,
                        exclusive=False,
                        read_timeout_ms=50,
                        write_timeout_ms=1000,
                    ),
                    lazy.serial,
                    platform=sys.platform,
                ),
                delivery,
                clock,
                read_quantum_s=0.002,
            )

        try:
            th_sid = f"s_th_{run_id}"[-24:].replace("-", "_")
            ph_sid = f"s_ph_{run_id}"[-24:].replace("-", "_")
            th_rig = _SessionRig(th_sid, thermostat_protocol(), th_factory, clock)
            rigs.append(th_rig)
            th_rig.open()

            ph_rig = _SessionRig(ph_sid, photometer_protocol(), ph_factory, clock)
            rigs.append(ph_rig)
            ph_rig.open()
            # Serial slave is open before polling the PTY master (pty_pair contract).
            loop_pty.start()

            bindings = {THERMOSTAT_ID: th_sid, PHOTOMETER_ID: ph_sid}
            handles: Mapping[str, Any] = {th_sid: th_rig.handle, ph_sid: ph_rig.handle}
            header = build_header(
                run_id,
                doc,
                bindings,
                handles,
                clock=clock,
                channel_summaries={
                    THERMOSTAT_ID: f"TCP 127.0.0.1:{srv_tcp.port}",
                    PHOTOMETER_ID: f"Serial {srv_pty.path}",
                },
            )
            journal = RunJournalWriter.create(
                data_root / "journal_runs",
                header=header,
                clock=clock,
                flush_interval_s=0.05,
            )
            store = SeriesStore(max_points_per_series=50_000)
            jps = JournaledProgramService(clock, timer, journal, series_store=store)
            start_mono = clock.monotonic_ns()
            wall0 = time.perf_counter()
            jps.start(doc, bindings, handles)
            wall_deadline = time.perf_counter() + 45.0
            try:
                while jps.done is None and time.perf_counter() < wall_deadline:
                    for rig in rigs:
                        rig.pump()
                    timer.run_due()
                    time.sleep(0.001)
                for _ in range(20):
                    for rig in rigs:
                        rig.pump()
                    timer.run_due()
                    if journal.stats.error is not None:
                        break
                    time.sleep(0.002)
                wall_elapsed = time.perf_counter() - wall0
                sim_elapsed = (clock.monotonic_ns() - start_mono) / 1e9
            finally:
                for rig in rigs:
                    rig.close()
                loop_tcp.stop()
                loop_pty.stop()

            done = jps.done
            read_res = read_journal(journal.layout.journal)
            assert done is not None, (
                f"T1 run timed out in state {jps.state}, preflight={jps.preflight_issues}"
            )
            outcome = str(done.outcome.value)
            verdicts = {
                k: str(v.value if hasattr(v, "value") else v) for k, v in done.verdicts.items()
            }
            rows = read_res.rows()
            t_s = samples_from_rows(rows, "t_series")
            a_s = samples_from_rows(rows, "a_series")
            return T1RunResult(
                run_id=run_id,
                document=doc,
                rows=rows,
                t_samples=t_s,
                a_samples=a_s,
                simulated_run_s=sim_elapsed,
                wall_elapsed_s=wall_elapsed,
                outcome=outcome,
                state_finished=jps.state is RunState.FINISHED,
                journal_clean=read_res.is_clean_finished,
                verdicts=verdicts,
                wire_commands={
                    "thermostat": tuple(th_dev.commands),
                    "photometer": tuple(ph_dev.commands),
                },
                series_counts={
                    "t_series": store.count((run_id, "t_series")),
                    "a_series": store.count((run_id, "a_series")),
                },
                serial_port_path=srv_pty.path,
                thermostat_session_id=th_sid,
                photometer_session_id=ph_sid,
            )
        finally:
            for rig in rigs:
                rig.close()
            loop_tcp.stop()
            loop_pty.stop()
