"""Virtual-time world sessions on one deterministic scheduler (AD A69, A72, W30).

No worker threads and no sleeping: ``Scheduler`` is the single time base for the
``Clock``, ``Timer`` callbacks, simulated ``Backend`` links and world physics. Wire
requests are built by the frame engine and replies are decoded by ``ResponseFramer``.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from protobench.application.frame_engine import build_frame
from protobench.application.ports import (
    Clock,
    Timer,
    TimerHandle,
    TransactionHandle,
)
from protobench.application.transport.ports import Backend
from protobench.application.transport.session import SessionStateError
from protobench.domain.expr import Value
from protobench.domain.model.experiment import ExperimentDocument, RoleBinding
from protobench.domain.model.protocol import Overrides, Protocol
from protobench.domain.program.runner import (
    CleanupVerdict,
    RunOutcome,
    DryRunDriver,
    DryRunReply,
    DryRunResult,
    JournalEntry,
    ProgramRunner,
    ProtocolPin,
    normalize_bindings,
)
from protobench.domain.receive import ResponsePlan
from protobench.domain.receive.framer import ResponseFramer
from protobench.domain.resolve.resolver import NO_OVERRIDES, resolve
from protobench.domain.simulator.device import Faults, Link
from protobench.domain.simulator.scheduler import Scheduler
from protobench.domain.simulator.world import SimulatorWorld, WorldConfig
from protobench.domain.simulator.world_devices import DeviceKind, WorldDevice, WorldDeviceFaults
from protobench.domain.simulator.world_protocol import (
    SPECTRO_PROTOCOL_ID,
    TH_PROTOCOL_ID,
    photometer_protocol,
    spectro_protocol,
    thermostat_protocol,
)
from protobench.domain.transport import Chunk, ControlOp, LateResponse, TxStatus

NS_PER_MS = 1_000_000
_DOWN_STATES = frozenset({"reconnecting", "failed", "stuck", "closed"})


class SchedulerClock:
    """``Clock`` port reading the single deterministic scheduler timestamp."""

    def __init__(self, scheduler: Scheduler) -> None:
        self._scheduler = scheduler

    def monotonic_ns(self) -> int:
        return self._scheduler.monotonic_ns()

    @property
    def now_ns(self) -> int:
        return self._scheduler.monotonic_ns()


class _TimerToken:
    def __init__(self, owner: SchedulerTimer, t_ns: int) -> None:
        self._owner = owner
        self.t_ns = t_ns
        self.cancelled = False

    def cancel(self) -> None:
        if not self.cancelled:
            self.cancelled = True
            self._owner.discard_token(self)


class SchedulerTimer:
    """``Timer`` port scheduling callbacks on the shared deterministic scheduler."""

    def __init__(self, scheduler: Scheduler) -> None:
        self._scheduler = scheduler
        self._tokens: set[_TimerToken] = set()

    def call_at(self, t_ns: int, cb: Callable[[], None]) -> TimerHandle:
        token = _TimerToken(self, max(t_ns, self._scheduler.monotonic_ns()))
        self._tokens.add(token)

        def run() -> None:
            if token.cancelled:
                return
            token.cancelled = True
            self._tokens.discard(token)
            cb()

        self._scheduler.at(token.t_ns, run)
        return token

    def discard_token(self, token: _TimerToken) -> None:
        self._tokens.discard(token)

    def pending_count(self) -> int:
        return sum(1 for t in self._tokens if not t.cancelled)


class _WorldLink(Link):
    def update_faults(self, faults: Faults) -> None:
        self._faults = faults


class WorldBackend:
    """Worker-free ``Backend`` over a world ``Device`` with per-request correlation.

    Every request frame accepted by ``WorldDevice`` gets a monotonic ``req_seq`` that
    tags its queued wire reply on the transport envelope only: ``write`` still sends
    raw ``frame_engine.build_frame`` bytes and ``read`` returns raw device wire bytes.
    Chunks belonging to expired or non-active sequences are never returned to the
    active caller; they are collected to whole frames and emitted as ``LateResponse``.
    """

    def __init__(self, device: WorldDevice, scheduler: Scheduler) -> None:
        self.device = device
        self.scheduler = scheduler
        self._origin = 0
        self._link: _WorldLink | None = None
        self._cancelled = False
        self.is_open = False
        self.last_control: ControlOp | None = None
        self.last_write_seq = 0
        self._active_seq: int | None = None
        self._explicit_active = False
        self._expired_seqs: set[int] = set()
        self._expired_order: list[int] = []
        self._late_buf: dict[int, bytearray] = {}
        self.late_events: list[LateResponse] = []
        self.on_late_response: Callable[[LateResponse], None] | None = None

    @property
    def active_seq(self) -> int | None:
        return self._active_seq

    @active_seq.setter
    def active_seq(self, value: int | None) -> None:
        self._active_seq = value
        self._explicit_active = True

    @property
    def has_late_buffered(self) -> bool:
        return bool(self._late_buf)

    def set_active(self, seq: int | None) -> None:
        self._active_seq = seq
        self._explicit_active = True

    def clear_active(self, seq: int) -> None:
        if self._active_seq == seq:
            self._active_seq = None

    def expire_request(self, seq: int) -> None:
        if seq <= 0 or seq in self._expired_seqs:
            return
        self._expired_seqs.add(seq)
        self._expired_order.append(seq)
        while len(self._expired_order) > 256:
            old = self._expired_order.pop(0)
            if old not in self._late_buf:
                self._expired_seqs.discard(old)

    def reset_correlation(self) -> None:
        self._active_seq = None
        self._expired_seqs.clear()
        self._expired_order.clear()
        self._late_buf.clear()

    def clear_late_buffers(self) -> None:
        self._late_buf.clear()

    def refresh_faults(self) -> None:
        if self._link is not None:
            self._link.update_faults(self.device.link_faults())

    def prune_device_late(self, keep: int = 32) -> int:
        return self.device.prune_expired_seqs(self._expired_seqs, keep)

    def _accepts_seq(self, seq: int) -> bool:
        if seq == 0:
            return True
        if seq in self._expired_seqs:
            return False
        if self._explicit_active:
            return seq == self._active_seq
        return seq == self.last_write_seq

    def _handle_late_chunk(self, seq: int, chunk: Chunk) -> bool:
        buf = self._late_buf.setdefault(seq, bytearray())
        buf.extend(chunk.data)
        if not chunk.frame_complete:
            return False
        wire = bytes(self._late_buf.pop(seq, bytearray()))
        ev = LateResponse(seq, self.scheduler.monotonic_ns(), wire)
        self.late_events.append(ev)
        if len(self.late_events) > 2048:
            del self.late_events[:512]
        cb = self.on_late_response
        if cb is not None:
            cb(ev)
        if not self.device.has_queued_seq(seq) and seq not in self._late_buf:
            if len(self._expired_order) > 128 and seq in self._expired_seqs:
                self._expired_seqs.discard(seq)
        return True

    def open(self) -> None:
        self._origin = self.scheduler.monotonic_ns()
        self._link = _WorldLink(self.device, self.device.link_faults())
        self._link.open(0)
        self._cancelled = False
        self.is_open = True
        self.reset_correlation()

    def _elapsed(self) -> int:
        if not self.is_open or self._link is None:
            raise ConnectionError("world backend is closed")
        if self._cancelled:
            raise InterruptedError("world backend cancelled")
        return max(0, self.scheduler.monotonic_ns() - self._origin)

    def write(self, data: bytes, timeout_s: float) -> int:
        if math.isfinite(timeout_s) and timeout_s < 0:
            raise ValueError("invalid write timeout")
        assert self._link is not None
        self.refresh_faults()
        n = self._link.write(data, self._elapsed(), stream=False)
        if self.device.last_consumed_seqs:
            self.last_write_seq = self.device.last_consumed_seqs[-1]
        return n

    def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
        if max_bytes < 1 or (math.isfinite(timeout_s) and timeout_s < 0):
            raise ValueError("invalid read arguments")
        if self._cancelled:
            raise InterruptedError("world backend cancelled")
        assert self._link is not None
        for _ in range(128):
            chunk = self._link.read(max_bytes, self._elapsed())
            if chunk is None:
                return None
            seq = self.device.produced_req_seq
            if self._accepts_seq(seq):
                return chunk
            self._handle_late_chunk(seq, chunk)
        return None

    def drain_late(self, max_chunks: int = 128) -> int:
        """Deliver and emit ready non-active/late frames without touching active bytes."""
        if not self.is_open or self._link is None or self._cancelled:
            return 0
        completed = 0
        for _ in range(max_chunks):
            head = self.device.head_queued_seq
            if head is None:
                if self._late_buf:
                    self._late_buf.clear()
                break
            if self._accepts_seq(head):
                break
            chunk = self._link.read(4096, self._elapsed())
            if chunk is None:
                break
            seq = self.device.produced_req_seq
            if self._handle_late_chunk(seq, chunk):
                completed += 1
        return completed

    def control(self, op: ControlOp) -> None:
        self.last_control = op

    def cancel(self) -> None:
        self._cancelled = True

    def close(self) -> None:
        if self._link is not None:
            self._link.close()
        self.is_open = False
        self._cancelled = False
        self.reset_correlation()


class WorldTxHandle:
    """Asynchronous ``TransactionHandle`` completed by scheduler callbacks."""

    def __init__(
        self,
        tx_id: int,
        session_id: str,
        owner: WorldVirtualSession,
        command_id: str,
    ) -> None:
        self.tx_id = tx_id
        self.session_id = session_id
        self.command_id = command_id
        self._owner = owner
        self._status = TxStatus.QUEUED
        self._values: dict[str, Value] = {}
        self._error = ""
        self._done = False
        self.sent_at_ns: int | None = None
        self.received_at_ns: int | None = None
        self._callbacks: list[Callable[[TransactionHandle], None]] = []

    @property
    def done(self) -> bool:
        return self._done

    @property
    def status(self) -> TxStatus:
        return self._status

    @property
    def values(self) -> Mapping[str, Value]:
        return dict(self._values)

    @property
    def error(self) -> str:
        return self._error

    def mark_sent(self, sent_ns: int) -> None:
        if not self._done:
            self._status = TxStatus.SENT
            self.sent_at_ns = sent_ns

    def on_done(self, cb: Callable[[TransactionHandle], None]) -> None:
        if self._done:
            cb(self)
        else:
            self._callbacks.append(cb)

    def cancel(self) -> None:
        if not self._done:
            self._owner.cancel_transaction(self)
            self.finish(TxStatus.CANCELLED, {}, "cancelled", self._owner.clock.monotonic_ns())

    def finish(
        self,
        status: TxStatus,
        values: Mapping[str, Value],
        error: str,
        now_ns: int,
    ) -> None:
        if self._done:
            return
        self._done = True
        self._status = status
        self._values = dict(values)
        self._error = error
        if status is not TxStatus.CANCELLED:
            self.received_at_ns = now_ns
        callbacks, self._callbacks = self._callbacks, []
        for cb in callbacks:
            cb(self)


@dataclass(slots=True)
class _Exchange:
    tx: WorldTxHandle
    wire: bytes
    framer: ResponseFramer
    command_id: str
    timeout_ms: int
    expect_response: bool
    at_ns: int
    deadline_ns: int = 0
    sent_ns: int = 0
    req_seq: int = 0


class WorldVirtualSession:
    """``SessionHandle`` over a ``WorldBackend`` with FIFO one-outstanding-per-session."""

    def __init__(
        self,
        session_id: str,
        protocol: Protocol,
        device: WorldDevice,
        scheduler: Scheduler,
        *,
        clock: Clock | None = None,
        timer: Timer | None = None,
        poll_step_ns: int = 500_000,
        owner: str = "w30-world",
    ) -> None:
        self.session_id = session_id
        self._protocol = protocol
        self.device = device
        self.scheduler = scheduler
        self._clock = clock or SchedulerClock(scheduler)
        self._timer = timer or SchedulerTimer(scheduler)
        self.poll_step_ns = max(1, poll_step_ns)
        self.owner = owner
        wb: WorldBackend = WorldBackend(device, scheduler)
        self.backend: Backend = wb
        self._raw_backend = wb
        self.link_state = "closed"
        self.released = False
        self.run_active = False
        self.reconnect_calls = 0
        self.outstanding = 0
        self.max_outstanding = 0
        self.decode_errors = 0
        self.sent_order: list[str] = []
        self.wire_events: list[tuple[int, str, bytes]] = []
        self.cancelled_ids: list[int] = []
        self.scheduled_sends: list[tuple[int | None, str]] = []
        self.read_at_ns: list[int | None] = []
        self.intervals: list[tuple[int, int, int]] = []
        self.txs: list[WorldTxHandle] = []
        self.late_responses: list[LateResponse] = []
        self.late_count = 0
        self._late_drain_scheduled = False
        self._seq_to_tx_id: dict[int, int] = {}
        self._queue: deque[_Exchange] = deque()
        self._active: _Exchange | None = None
        self._tx_seq = 0
        self._state_listeners: list[Callable[[str], None]] = []
        self._frame_listeners: list[Callable[[object], None]] = []
        wb.on_late_response = self._on_late_response
        self._backend_open()
        self.link_state = "open"

    @property
    def raw_backend(self) -> WorldBackend:
        return self._raw_backend

    def _on_late_response(self, ev: LateResponse) -> None:
        tx_id = self._seq_to_tx_id.get(ev.tx_id, ev.tx_id)
        mapped = LateResponse(tx_id, ev.t_ns, ev.data)
        self.late_responses.append(mapped)
        if len(self.late_responses) > 1024:
            del self.late_responses[:256]
        self.late_count += 1
        for cb in tuple(self._frame_listeners):
            cb(mapped)

    def _backend_open(self) -> None:
        wb = self._raw_backend
        if not wb.is_open:
            wb.open()

    def open(self) -> None:
        if self.released:
            raise SessionStateError("channel.error.not_open")
        self._backend_open()
        self.link_state = "open"

    def protocol(self) -> object:
        return self._protocol

    def begin_run(self) -> None:
        self.run_active = True

    def subscribe_state(self, listener: Callable[[str], None]) -> Callable[[], None]:
        self._state_listeners.append(listener)

        def unsub() -> None:
            if listener in self._state_listeners:
                self._state_listeners.remove(listener)

        return unsub

    def subscribe_frames(self, listener: Callable[[object], None]) -> Callable[[], None]:
        self._frame_listeners.append(listener)

        def unsub() -> None:
            if listener in self._frame_listeners:
                self._frame_listeners.remove(listener)

        return unsub

    def set_link_state(self, state: str) -> None:
        if state == "open" and not self.released:
            self._backend_open()
            self.link_state = "open"
            for cb in tuple(self._state_listeners):
                cb(state)
            self._pump()
            return
        self.link_state = state
        if state in _DOWN_STATES:
            for ex in list(self._queue) + ([self._active] if self._active is not None else []):
                if not ex.tx.done:
                    ex.tx.finish(TxStatus.ERROR, {}, "disconnected", self._clock.monotonic_ns())
            self._queue.clear()
            self._active = None
            self.outstanding = 0
            self.device.discard()
            wb = self._raw_backend
            wb.close()
        for cb in tuple(self._state_listeners):
            cb(state)

    def reconnect(self) -> bool:
        self.reconnect_calls += 1
        if self.released:
            return False
        try:
            self.device.check(self.scheduler.monotonic_ns())
        except ConnectionError:
            self.set_link_state("failed")
            return False
        self.device.disconnect()
        self._backend_open()
        self.link_state = "open"
        for cb in tuple(self._state_listeners):
            cb("open")
        self._pump()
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
        resolved = resolve(proto, command_id, override or NO_OVERRIDES)
        if resolved.issues:
            raise ValueError(resolved.issues[0].code)
        built = build_frame(resolved, params)
        if built.issues:
            raise ValueError(built.issues[0].code)
        plan = ResponsePlan.for_command(resolved, params=params)
        budget_ms = (
            timeout_ms
            if timeout_ms is not None
            else (resolved.settings.timing.response_timeout_ms or 500)
        )
        self._tx_seq += 1
        tx = WorldTxHandle(self._tx_seq, self.session_id, self, command_id)
        self.txs.append(tx)
        ex = _Exchange(
            tx=tx,
            wire=built.wire,
            framer=plan.create_framer(False),
            command_id=command_id,
            timeout_ms=max(1, budget_ms),
            expect_response=expect_response,
            at_ns=max(self._clock.monotonic_ns(), at_ns)
            if at_ns is not None
            else self._clock.monotonic_ns(),
        )
        self._queue.append(ex)
        self.scheduled_sends.append((at_ns, command_id))
        if command_id == "read":
            self.read_at_ns.append(at_ns)
        self._pump()
        return tx

    @property
    def clock(self) -> Clock:
        return self._clock

    def cancel_transaction(self, tx: WorldTxHandle) -> None:
        self.cancelled_ids.append(tx.tx_id)
        self._queue = deque(ex for ex in self._queue if ex.tx is not tx)
        if self._active is not None and self._active.tx is tx:
            ex = self._active
            self.device.discard()
            if ex.req_seq:
                self._raw_backend.expire_request(ex.req_seq)
            self._raw_backend.clear_active(ex.req_seq)
            self._raw_backend.clear_late_buffers()
            self._active = None
            self.outstanding = max(0, self.outstanding - 1)
        self._pump()
        if self.device.queued_frames > 0:
            self._schedule_late_drain()

    def _pump(self) -> None:
        if self._active is not None or self.released:
            return
        while self._queue and self._queue[0].tx.done:
            self._queue.popleft()
        if not self._queue:
            return
        ex = self._queue[0]
        now = self._clock.monotonic_ns()
        if ex.at_ns > now:
            self._timer.call_at(ex.at_ns, self._pump)
            return
        self._queue.popleft()
        if self.link_state != "open" or self.released:
            ex.tx.finish(TxStatus.ERROR, {}, "disconnected", now)
            self._timer.call_at(now, self._pump)
            return
        try:
            self.device.check(now)
            self.backend.write(ex.wire, timeout_s=ex.timeout_ms / 1000.0)
        except (ConnectionError, OSError, InterruptedError):
            self._lose_link(now)
            ex.tx.finish(TxStatus.ERROR, {}, "disconnected", now)
            return
        self._active = ex
        ex.sent_ns = now
        ex.req_seq = self._raw_backend.last_write_seq
        self._raw_backend.set_active(ex.req_seq)
        self._seq_to_tx_id[ex.req_seq] = ex.tx.tx_id
        if len(self._seq_to_tx_id) > 1024:
            oldest = next(iter(self._seq_to_tx_id))
            self._seq_to_tx_id.pop(oldest, None)
        ex.deadline_ns = now + ex.timeout_ms * NS_PER_MS
        ex.tx.mark_sent(now)
        self.sent_order.append(ex.command_id)
        self.wire_events.append((now, ex.command_id, ex.wire))
        self.outstanding += 1
        self.max_outstanding = max(self.max_outstanding, self.outstanding)
        if not ex.expect_response:
            self._finish_exchange(ex, TxStatus.ANSWERED, {}, "")
            return
        self._timer.call_at(ex.deadline_ns, lambda: self._on_timeout(ex))
        self._timer.call_at(now + self.poll_step_ns, lambda: self._poll(ex))

    def _schedule_late_drain(self) -> None:
        if self._late_drain_scheduled or self.released or self.link_state != "open":
            return
        if self.device.queued_frames <= 0 and not self._raw_backend.has_late_buffered:
            return
        self._late_drain_scheduled = True
        interval = max(self.poll_step_ns, NS_PER_MS)
        self._timer.call_at(self._clock.monotonic_ns() + interval, self._drain_late)

    def _drain_late(self) -> None:
        self._late_drain_scheduled = False
        if self.released or self.link_state != "open" or not self._raw_backend.is_open:
            return
        self._raw_backend.drain_late()
        self._schedule_late_drain()

    def _lose_link(self, now: int) -> None:
        wb = self._raw_backend
        wb.close()
        self.device.discard()
        active = self._active
        self._active = None
        self.outstanding = 0
        if active is not None and not active.tx.done:
            active.tx.finish(TxStatus.ERROR, {}, "disconnected", now)
        self.set_link_state("closed")

    def _on_timeout(self, ex: _Exchange) -> None:
        if self._active is ex and not ex.tx.done:
            now = self._clock.monotonic_ns()
            self._finish_exchange(ex, TxStatus.TIMEOUT, {}, "timeout", finish_ns=now)

    def _poll(self, ex: _Exchange) -> None:
        if self._active is not ex or ex.tx.done:
            return
        now = self._clock.monotonic_ns()
        if now >= ex.deadline_ns:
            return
        try:
            self.device.check(now)
            chunk = self.backend.read(4096, 0.0)
        except (ConnectionError, OSError, InterruptedError):
            self._lose_link(now)
            return
        if chunk is not None:
            records = ex.framer.feed(chunk.data, now, complete=chunk.frame_complete)
            for rec in records:
                if rec.problem is None and rec.matches:
                    vals = {bv.id: bv.value for bv in rec.values if bv.field}
                    self._finish_exchange(ex, TxStatus.ANSWERED, vals, "", finish_ns=now)
                    return
            if records:
                self.decode_errors += 1
        self._timer.call_at(min(ex.deadline_ns, now + self.poll_step_ns), lambda: self._poll(ex))

    def _finish_exchange(
        self,
        ex: _Exchange,
        status: TxStatus,
        values: Mapping[str, Value],
        error: str,
        *,
        finish_ns: int | None = None,
    ) -> None:
        if ex.tx.done:
            return
        now = self._clock.monotonic_ns() if finish_ns is None else finish_ns
        if ex.req_seq:
            self._raw_backend.expire_request(ex.req_seq)
        self._raw_backend.clear_active(ex.req_seq)
        if self._active is ex:
            self._active = None
        self.outstanding = max(0, self.outstanding - 1)
        self.intervals.append((ex.sent_ns, now, ex.tx.tx_id))
        ex.tx.finish(status, values, error, now)
        self._raw_backend.prune_device_late(keep=32)
        self._pump()
        self._schedule_late_drain()

    def release(self) -> None:
        if self.released:
            return
        self.released = True
        now = self._clock.monotonic_ns()
        pending = list(self._queue) + ([self._active] if self._active is not None else [])
        self._queue.clear()
        self._active = None
        self.outstanding = 0
        for ex in pending:
            ex.tx.finish(TxStatus.CANCELLED, {}, "cancelled", now)
        self.device.discard()
        wb = self._raw_backend
        wb.close()


class WorldFaultController:
    """Scenario and D10 fault injection API over world devices (W30, ES D10/A68)."""

    def __init__(
        self,
        world: SimulatorWorld,
        thermostat: WorldDevice | None = None,
        photometers: Mapping[str, WorldDevice] | None = None,
    ) -> None:
        self.world = world
        self.thermostat = thermostat
        self.photometers: dict[str, WorldDevice] = dict(photometers or {})

    def _primary_ph(self, photometer_id: str | None = None) -> WorldDevice:
        if photometer_id is not None:
            return self.photometers[photometer_id]
        if not self.photometers:
            raise KeyError("no photometer registered")
        return next(iter(self.photometers.values()))

    def never_settle(self, enabled: bool = True, amplitude_c: float = 0.3) -> None:
        self.world.set_never_settle(enabled, amplitude_c)
        if self.thermostat is not None:
            self.thermostat.faults.never_settle = enabled
            self.thermostat.faults.osc_amplitude_c = amplitude_c

    def runaway(
        self, target_c: float = 96.0, *, ramp_s: float | None = None, at_ns: int | None = None
    ) -> None:
        self.world.start_runaway(target_c, ramp_s=ramp_s, at_ns=at_ns)

    def thermostat_mute(self, muted: bool = True, *, cleanup_only: bool = False) -> None:
        if self.thermostat is None:
            raise ValueError("no thermostat registered")
        if cleanup_only:
            drop = set(self.thermostat.faults.drop_commands)
            if muted:
                drop.add("lamp_off")
            else:
                drop.discard("lamp_off")
            self.thermostat.faults.drop_commands = frozenset(drop)
        else:
            self.thermostat.faults.mute = muted
            self.world.thermostat_muted = muted

    def pull_photometer_cable(self, photometer_id: str | None = None) -> None:
        dev = self._primary_ph(photometer_id)
        dev.faults.cable_pulled = True
        dev.discard()

    def replug_photometer_cable(self, photometer_id: str | None = None) -> None:
        dev = self._primary_ph(photometer_id)
        if not dev.faults.gone:
            dev.faults.cable_pulled = False

    def photometer_gone(self, photometer_id: str | None = None) -> None:
        dev = self._primary_ph(photometer_id)
        dev.faults.gone = True
        dev.faults.cable_pulled = True
        dev.discard()

    def clear_photometer_faults(self, photometer_id: str | None = None) -> None:
        dev = self._primary_ph(photometer_id)
        dev.faults.gone = False
        dev.faults.cable_pulled = False
        dev.faults.mute = False


class VirtualWorldRig:
    """Factory and deterministic pump driver for virtual world sessions on one scheduler."""

    def __init__(
        self,
        world: SimulatorWorld | None = None,
        *,
        config: WorldConfig | None = None,
        seed: int = 42,
        start_ns: int = 1_000_000_000,
    ) -> None:
        self.scheduler = Scheduler()
        self.scheduler.advance_to(start_ns)
        self.clock = SchedulerClock(self.scheduler)
        self.timer = SchedulerTimer(self.scheduler)
        self.world = world or SimulatorWorld(config, seed=seed, clock=self.clock)
        self.handles: list[WorldVirtualSession] = []
        self.faults = WorldFaultController(self.world)

    def add_session(
        self, session_id: str, protocol: Protocol, device: WorldDevice
    ) -> WorldVirtualSession:
        h = WorldVirtualSession(
            session_id,
            protocol,
            device,
            self.scheduler,
            clock=self.clock,
            timer=self.timer,
        )
        self.handles.append(h)
        return h

    def add_thermostat(
        self,
        session_id: str = "s_th",
        protocol: Protocol | None = None,
        *,
        faults: WorldDeviceFaults | None = None,
    ) -> WorldVirtualSession:
        proto = protocol or thermostat_protocol()
        device = WorldDevice(
            self.world,
            proto,
            kind="thermostat",
            clock=self.clock,
            faults=faults,
        )
        h = self.add_session(session_id, proto, device)
        if self.faults.thermostat is None:
            self.faults.thermostat = device
        return h

    def add_photometer(
        self,
        session_id: str = "s_ph",
        protocol: Protocol | None = None,
        *,
        faults: WorldDeviceFaults | None = None,
        role_name: str | None = None,
    ) -> WorldVirtualSession:
        proto = protocol or photometer_protocol()
        device = WorldDevice(
            self.world,
            proto,
            kind="photometer",
            clock=self.clock,
            faults=faults,
        )
        h = self.add_session(session_id, proto, device)
        self.faults.photometers[role_name or session_id] = device
        return h

    def add_spectro(
        self, session_id: str = "sess_spectro", protocol: Protocol | None = None
    ) -> WorldVirtualSession:
        proto = protocol or spectro_protocol()
        device = WorldDevice(self.world, proto, kind="spectro", clock=self.clock)
        return self.add_session(session_id, proto, device)

    def advance_to(self, t_ns: int) -> None:
        self.scheduler.advance_to(t_ns)
        self.world.advance_to(self.scheduler.monotonic_ns())

    def advance_ms(self, ms: float) -> None:
        self.advance_to(self.clock.now_ns + int(round(ms * NS_PER_MS)))

    def pump_until(
        self,
        predicate: Callable[[], bool],
        *,
        timeout_ms: float = 10_000,
        step_ms: float | None = None,
    ) -> bool:
        end = self.clock.now_ns + int(timeout_ms * NS_PER_MS)
        max_step_ns = max(1, int(step_ms * NS_PER_MS)) if step_ms else 0
        for _ in range(200_000):
            self.scheduler.advance_to(self.clock.now_ns)
            self.world.advance_to(self.scheduler.monotonic_ns())
            if predicate():
                return True
            if self.clock.now_ns >= end:
                break
            nxt = self.scheduler.next_time(end)
            target = min(end, max(self.clock.now_ns + 1, nxt))
            if max_step_ns:
                target = min(target, self.clock.now_ns + max_step_ns)
            self.advance_to(target)
        return predicate()

    def close(self) -> None:
        for h in self.handles:
            h.release()
        self.advance_to(self.clock.now_ns + 1)


@dataclass(frozen=True, slots=True)
class WorldDryRunResult:
    result: DryRunResult
    rows: tuple[dict[str, Value | None], ...]
    responses: tuple[tuple[str, str, int, dict[str, Value]], ...]

    @property
    def outcome(self) -> RunOutcome:
        return self.result.outcome

    @property
    def journal(self) -> tuple[JournalEntry, ...]:
        return self.result.journal

    @property
    def verdicts(self) -> Mapping[str, CleanupVerdict]:
        return self.result.verdicts

    @property
    def virtual_elapsed_ns(self) -> int:
        return self.result.virtual_elapsed_ns

    @property
    def wall_elapsed_ns(self) -> int:
        return self.result.wall_elapsed_ns


class _BridgeClock:
    def __init__(self, start_ns: int) -> None:
        self.now_ns = start_ns

    def monotonic_ns(self) -> int:
        return self.now_ns


class _DryRunWorldBridge:
    def __init__(
        self,
        world: SimulatorWorld,
        document: ExperimentDocument,
        role_kinds: Mapping[str, DeviceKind] | None = None,
    ) -> None:
        self.world = world
        self.clock = _BridgeClock(1_000_000_000)
        self.devices: dict[str, WorldDevice] = {}
        self.records: list[tuple[str, str, int, dict[str, Value]]] = []
        for role in document.roles:
            kind = self._kind_for(role.id, role.protocol.id if role.protocol else "", role_kinds)
            proto = self._protocol_for(kind)
            self.devices[role.id] = WorldDevice(
                world, proto, kind=kind, clock=self.clock, reply_delay_ns=2 * NS_PER_MS
            )

    @staticmethod
    def _kind_for(
        role_id: str, proto_id: str, overrides: Mapping[str, DeviceKind] | None
    ) -> DeviceKind:
        if overrides and role_id in overrides:
            return overrides[role_id]
        if proto_id == TH_PROTOCOL_ID or "therm" in role_id.lower() or role_id == "th":
            return "thermostat"
        if proto_id == SPECTRO_PROTOCOL_ID or "spectro" in role_id.lower():
            return "spectro"
        return "photometer"

    @staticmethod
    def _protocol_for(kind: DeviceKind) -> Protocol:
        if kind == "thermostat":
            return thermostat_protocol()
        if kind == "spectro":
            return spectro_protocol()
        return photometer_protocol()

    def respond(
        self, role: str, command_id: str, params: Mapping[str, Value], sent_at_ns: int
    ) -> DryRunReply | None:
        device = self.devices.get(role)
        if device is None:
            return None
        self.clock.now_ns = max(self.clock.now_ns, sent_at_ns)
        result = device.simulate_exchange(command_id, params, sent_at_ns)
        if result is None:
            return None
        values, delay_ns = result
        self.records.append((role, command_id, sent_at_ns, dict(values)))
        return DryRunReply(values=values, delay_ns=delay_ns)


def dry_run_on_world(
    document: ExperimentDocument,
    *,
    world_factory: Callable[[], SimulatorWorld] | None = None,
    config: WorldConfig | None = None,
    seed: int = 42,
    time_scale: float = 1.0,
    latency_ms: int = 5,
    prompt_answer: Value = True,
    bindings: Mapping[str, str] | Iterable[RoleBinding] | None = None,
    role_kinds: Mapping[str, DeviceKind] | None = None,
    max_ticks: int = 200_000,
) -> WorldDryRunResult:
    """Run an experiment dry run backed by world physics and real frame encode/decode."""
    if time_scale <= 0:
        raise ValueError("time_scale must be positive")
    bmap: dict[str, str] = (
        normalize_bindings(bindings)
        if bindings is not None
        else {r.id: r.id for r in document.roles}
    )
    world = world_factory() if world_factory is not None else SimulatorWorld(config, seed=seed)
    bridge = _DryRunWorldBridge(world, document, role_kinds)
    pins = {sid: ProtocolPin() for sid in bmap.values()}
    start_now = 1_000_000_000
    runner = ProgramRunner.start(document, pins, start_now, bindings=bmap)
    driver = DryRunDriver(
        runner,
        start_now,
        time_scale=time_scale,
        latency_ms=latency_ms,
        prompt_answer=prompt_answer,
        max_ticks=max_ticks,
        responder=bridge.respond,
    )
    result = driver.run()
    rows = tuple(dict(r.values) for r in driver.records)
    return WorldDryRunResult(result=result, rows=rows, responses=tuple(bridge.records))
