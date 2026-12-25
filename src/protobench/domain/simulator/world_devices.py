"""World-backed simulator devices speaking real protocol frames (W30)."""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Literal

from protobench.domain.expr import Value
from protobench.domain.frame.builder import build
from protobench.domain.model.layout import Field
from protobench.domain.model.protocol import Protocol
from protobench.domain.receive import ResponsePlan
from protobench.domain.resolve.resolver import ResolvedCommand, resolve
from protobench.domain.simulator.device import MAX_IO, Faults, Perfect
from protobench.domain.simulator.world import SimulatorWorld, WorldClockPort
from protobench.domain.transport import Chunk

DeviceKind = Literal["thermostat", "photometer", "spectro"]


@dataclass(slots=True)
class WorldDeviceFaults:
    """Per-device fault knobs (D10 M1 link faults plus scenario disconnect/mute faults)."""

    mute: bool = False
    never_settle: bool = False
    osc_amplitude_c: float | None = None
    cable_pulled: bool = False
    gone: bool = False
    drop_commands: frozenset[str] = frozenset()
    stall_until_ns: int = 0
    trickle_chunk_size: int = MAX_IO
    trickle_gap_ns: int = 0
    late_reply_ns: int = 0
    flap_up_ns: int = 0
    flap_down_ns: int = 0

    def link_faults(self) -> Faults:
        return Faults(
            stall_until_ns=self.stall_until_ns,
            late_ns=self.late_reply_ns,
            chunk_size=self.trickle_chunk_size,
            gap_ns=self.trickle_gap_ns,
            up_ns=self.flap_up_ns,
            down_ns=self.flap_down_ns,
        )


class WorldDevice(Perfect):
    """A simulated device backed by ``SimulatorWorld`` and frame-engine replies."""

    def __init__(
        self,
        world: SimulatorWorld,
        protocol: Protocol,
        *,
        kind: DeviceKind,
        clock: WorldClockPort | None = None,
        faults: WorldDeviceFaults | None = None,
        reply_delay_ns: int | None = None,
        measurement_delay_ns: int | None = None,
    ) -> None:
        self._frame_meta: deque[tuple[int, str]] = deque()
        self._tag_seq = 0
        self._tag_cmd = ""
        self._next_req_seq = 0
        self.last_consumed_seqs: list[int] = []
        self.produced_req_seq = 0
        super().__init__()
        self.world = world
        self.protocol = protocol
        self.kind = kind
        self.field_name = (
            "T" if kind == "thermostat" else "A" if kind == "photometer" else "reading"
        )
        self._clock = clock
        self._fallback_now = 0
        self._last_at_ns = 0
        self.faults = faults or WorldDeviceFaults()
        self.reply_delay_ns = (
            world.config.thermostat_reply_delay_ms * 1_000_000
            if reply_delay_ns is None
            else reply_delay_ns
        )
        self.measurement_delay_ns = (
            world.config.measurement_delay_ms * 1_000_000
            if measurement_delay_ns is None
            else measurement_delay_ns
        )
        self.lamp_on = kind != "spectro"
        self.heater_on = kind == "thermostat"
        self.power_on = False
        self.wavelength_nm = 540
        self.running = False
        self.read_count = 0
        self.set_count = 0
        self.measure_count = 0
        self.outstanding = 0
        self.max_outstanding = 0
        self.command_log: list[str] = []
        self.wire_frames: list[bytes] = []
        self.wire_times_ns: list[int] = []
        self.wire_events: list[tuple[int, str, bytes]] = []
        self.read_times_ns: list[int] = []
        self.decode_errors = 0
        self._rx = bytearray()
        self._dev_lock = threading.RLock()
        self._cmd_by_code: dict[int, str] = {}
        self._req_len: dict[int, int] = {}
        self._resolved: dict[str, ResolvedCommand] = {}
        self._byteorder: Literal["big", "little"] = "big"
        for cmd in protocol.commands:
            r = resolve(protocol, cmd.id)
            if r.issues:
                continue
            built_req = build(r)
            if built_req.issues or not built_req.wire:
                continue
            self._cmd_by_code[built_req.wire[0]] = cmd.id
            self._req_len[built_req.wire[0]] = len(built_req.wire)
            self._resolved[cmd.id] = r
            self._byteorder = "little" if r.settings.byte_order == "little" else "big"
        if not self._cmd_by_code:
            raise ValueError("world device protocol has no encodable request commands")

    def link_faults(self) -> Faults:
        return self.faults.link_faults()

    def _world_now(self, link_now_ns: int) -> int:
        if self._clock is not None:
            return self._clock.monotonic_ns()
        self._fallback_now = max(self._fallback_now, link_now_ns)
        return max(self._fallback_now, self.world.now_ns)

    def check(self, now_ns: int) -> None:
        if self.faults.cable_pulled:
            raise ConnectionError("simulated cable pulled")
        if self.faults.gone:
            raise ConnectionError("simulated device gone")

    @property
    def queued_frames(self) -> int:
        with self._dev_lock:
            return len(self._frames)

    @property
    def head_queued_seq(self) -> int | None:
        with self._dev_lock:
            self._sync_meta_locked()
            return self._frame_meta[0][0] if self._frame_meta else None

    @property
    def req_seq(self) -> int:
        with self._dev_lock:
            return self._next_req_seq

    def has_queued_seq(self, seq: int) -> bool:
        with self._dev_lock:
            return any(s == seq for s, _cmd in self._frame_meta)

    def add_response(self, data: bytes, ready_ns: int = 0, *, copies: int = 1) -> None:
        with self._dev_lock:
            super().add_response(data, ready_ns, copies=copies)
            self._frame_meta.extend([(self._tag_seq, self._tag_cmd)] * copies)

    def discard(self) -> None:
        with self._dev_lock:
            super().discard()
            self._frame_meta.clear()
            self._offset = 0
            self._queued = 0

    def produce(self, size: int, now_ns: int) -> Chunk | None:
        with self._dev_lock:
            self._sync_meta_locked()
            item = super().produce(size, now_ns)
            if item is not None:
                if self._frame_meta:
                    self.produced_req_seq = self._frame_meta[0][0]
                else:
                    self.produced_req_seq = 0
                if item.frame_complete:
                    self.outstanding = max(0, self.outstanding - 1)
                    if self._frame_meta:
                        self._frame_meta.popleft()
                self._sync_meta_locked()
            return item

    def prune_expired_seqs(self, expired_seqs: set[int], keep: int = 32) -> int:
        """Drop oldest queued frames of expired sequences above ``keep`` to bound RAM."""
        with self._dev_lock:
            self._sync_meta_locked()
            items = list(self._frames)
            metas = list(self._frame_meta)
            eligible = [
                i
                for i, (seq, _cmd) in enumerate(metas)
                if seq in expired_seqs and not (i == 0 and self._offset != 0)
            ]
            excess = max(0, len(eligible) - max(0, keep))
            if excess <= 0:
                return 0
            drop_idx = set(eligible[:excess])
            self._frames = deque(f for i, f in enumerate(items) if i not in drop_idx)
            self._frame_meta = deque(m for i, m in enumerate(metas) if i not in drop_idx)
            self._queued = sum(len(d) for _r, d in self._frames) - self._offset
            return excess

    def _sync_meta_locked(self) -> None:
        while len(self._frame_meta) > len(self._frames):
            self._frame_meta.popleft()

    def disconnect(self) -> None:
        with self._dev_lock:
            self._rx.clear()
            super().disconnect()
            self._sync_meta_locked()

    def reset(self) -> None:
        with self._dev_lock:
            super().reset()
            self._rx.clear()
            self.outstanding = 0

    def consume(self, data: bytes, now_ns: int, ready_ns: int = 0) -> None:
        with self._dev_lock:
            self.last_consumed_seqs = []
            self.check(now_ns)
            self._rx.extend(data)
            for _ in range(1024):
                if not self._rx:
                    return
                code = self._rx[0]
                need = self._req_len.get(code)
                if need is None:
                    del self._rx[0]
                    continue
                if len(self._rx) < need:
                    return
                frame = bytes(self._rx[:need])
                del self._rx[:need]
                self._accept_frame(frame, now_ns, ready_ns)

    def _accept_frame(self, frame: bytes, now_ns: int, ready_ns: int) -> None:
        name = self._cmd_by_code[frame[0]]
        self._next_req_seq += 1
        seq = self._next_req_seq
        self.last_consumed_seqs.append(seq)
        w_now = self._world_now(now_ns)
        self.command_log.append(name)
        self.wire_frames.append(frame)
        self.wire_times_ns.append(w_now)
        self.wire_events.append((w_now, name, frame))
        values, delay_ns = self._compute_fields(name, w_now, frame=frame, params=None)
        if values is None:
            return
        wire_reply = self._encode_reply(name, values)
        self._tag_seq = seq
        self._tag_cmd = name
        try:
            self.add_response(wire_reply, max(now_ns, ready_ns) + delay_ns)
        finally:
            self._tag_seq = 0
            self._tag_cmd = ""
        self.outstanding += 1
        self.max_outstanding = max(self.max_outstanding, self.outstanding)

    def _encode_reply(self, command_id: str, values: Mapping[str, Value]) -> bytes:
        resolved = self._resolved[command_id]
        blocks = tuple(
            replace(b, value=values[b.id]) if isinstance(b, Field) and b.id in values else b
            for b in (resolved.response or ())
        )
        rr = replace(resolved, blocks=blocks, rules=())
        built = build(rr)
        if built.issues or not built.wire:
            raise ValueError("world reply frame build failed")
        return built.wire

    def _is_dropped(self, name: str) -> bool:
        if self.faults.mute or name in self.faults.drop_commands:
            return True
        return self.kind == "thermostat" and self.world.thermostat_muted

    def _compute_fields(
        self,
        name: str,
        at_ns: int,
        *,
        frame: bytes | None,
        params: Mapping[str, Value] | None,
    ) -> tuple[dict[str, Value] | None, int]:
        self.world.advance_to(at_ns)
        self._last_at_ns = at_ns
        if self._is_dropped(name):
            return None, self.reply_delay_ns
        if self.kind == "thermostat":
            return self._compute_thermostat(name, at_ns, frame, params)
        if self.kind == "photometer":
            return self._compute_photometer(name, at_ns)
        return self._compute_spectro(name, frame, params)

    def _compute_thermostat(
        self,
        name: str,
        at_ns: int,
        frame: bytes | None,
        params: Mapping[str, Value] | None,
    ) -> tuple[dict[str, Value], int]:
        delay = self.reply_delay_ns
        self.heater_on = self.world.heater_on
        if name == "set_t":
            raw = (
                int.from_bytes(frame[1:3], self._byteorder)
                if frame is not None
                else int((params or {}).get("target", 25))
            )
            self.world.set_setpoint(float(raw), at_ns=at_ns)
            self.set_count += 1
            value = self.world.read_temperature(at_ns)
        elif name == "read_t":
            self.read_count += 1
            osc = self.faults.osc_amplitude_c
            if self.faults.never_settle and osc is None:
                osc = 0.3
            value = self.world.read_temperature(
                at_ns, osc_amplitude_c=osc if self.faults.never_settle else None
            )
        elif name == "runaway":
            self.world.start_runaway(at_ns=at_ns)
            value = self.world.temp_c
        elif name == "lamp_off":
            value = self.world.safe_off(at_ns=at_ns)
            self.lamp_on = False
            self.heater_on = False
        else:
            value = self.world.read_temperature(at_ns)
        return {self.field_name: float(value), "status": 0}, delay

    def _compute_photometer(self, name: str, at_ns: int) -> tuple[dict[str, Value], int]:
        if name == "start":
            self.lamp_on = True
            self.world.set_variable("photometer_lamp_on", True)
            self.world.set_variable("lamp_on", True)
            self.measure_count += 1
            value = self.world.read_absorbance(at_ns) if self.lamp_on else 0.0
            delay = self.measurement_delay_ns if self.measurement_delay_ns else self.reply_delay_ns
            return {self.field_name: float(value), "status": 0}, delay
        if name in ("measure", "read_a"):
            self.measure_count += 1
            value = self.world.read_absorbance(at_ns) if self.lamp_on else 0.0
            delay = (
                self.measurement_delay_ns
                if name == "measure" and self.measurement_delay_ns
                else self.reply_delay_ns
            )
            return {self.field_name: float(value), "status": 0}, delay
        self.lamp_on = False
        self.world.set_variable("photometer_lamp_on", False)
        self.world.set_variable("lamp_on", False)
        return {self.field_name: 0.0, "status": 0}, self.reply_delay_ns

    def _compute_spectro(
        self,
        name: str,
        frame: bytes | None,
        params: Mapping[str, Value] | None,
    ) -> tuple[dict[str, Value], int]:
        status = 0
        value: int
        if name == "power":
            on_raw = (
                frame[1]
                if frame is not None and len(frame) > 1
                else int((params or {}).get("on", 1))
            )
            self.power_on = bool(on_raw)
            self.world.set_variable("spectro_power_on", self.power_on)
            value = 1 if self.power_on else 0
        elif name == "set_wl":
            wl = (
                int.from_bytes(frame[1:3], self._byteorder)
                if frame is not None
                else int((params or {}).get("wl", 540))
            )
            self.wavelength_nm = wl
            self.world.set_variable("wavelength_nm", wl)
            value = wl
        elif name == "start":
            self.running = True
            self.world.set_variable("spectro_running", True)
            value = 1
        elif name == "read":
            self.read_count += 1
            self.read_times_ns.append(self._last_at_ns)
            if not (self.power_on and self.running):
                status = 1
            value = (self.wavelength_nm + self.read_count) % 65000
        elif name == "lamp_off":
            self.power_on = False
            self.running = False
            self.world.set_variable("spectro_power_on", False)
            self.world.set_variable("spectro_running", False)
            value = 0
        else:
            value = 0
        return {self.field_name: value, "status": status}, self.reply_delay_ns

    def simulate_exchange(
        self, command_id: str, params: Mapping[str, Value], at_ns: int
    ) -> tuple[dict[str, Value], int] | None:
        """Frame-encoded/decoded round trip without touching the live Perfect queue."""
        with self._dev_lock:
            try:
                self.check(at_ns)
            except ConnectionError:
                return None
            r = self._resolved.get(command_id)
            if r is None:
                r = resolve(self.protocol, command_id)
            built_req = build(r, params)
            if built_req.issues:
                return None
            values, delay_ns = self._compute_fields(command_id, at_ns, frame=None, params=params)
            if values is None:
                return None
            wire_reply = self._encode_reply(command_id, values)
            plan = ResponsePlan.for_command(r, params=params)
            framer = plan.create_framer(False)
            for rec in framer.feed(wire_reply, at_ns, complete=True):
                if rec.problem is None and rec.matches:
                    decoded: dict[str, Value] = {bv.id: bv.value for bv in rec.values if bv.field}
                    return decoded, delay_ns
            self.decode_errors += 1
            return None

    def simulate_wire_exchange(
        self, wire_request: bytes, link_now_ns: int, ready_ns: int = 0
    ) -> None:
        """Public helper to inject raw wire bytes through the normal consume path."""
        self.consume(wire_request, link_now_ns, ready_ns)
