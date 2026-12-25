"""Real TCP and Linux Serial PTY harnesses backed by one shared W30 world."""

from __future__ import annotations

import importlib
import sys
import threading
import time
from collections.abc import Callable
from contextlib import ExitStack
from types import ModuleType

from protobench.application.ports import TimerHandle
from protobench.application.programs import ChannelSessionHandle
from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.session import ChannelSession
from protobench.domain.model.protocol import Protocol
from protobench.domain.network import TcpSettings
from protobench.domain.serial import SerialSettings
from protobench.domain.simulator.device import Device, Faults
from protobench.domain.simulator.world import SimulatorWorld, WorldConfig
from protobench.domain.simulator.world_devices import WorldDevice
from protobench.domain.simulator.world_protocol import (
    photometer_protocol,
    thermostat_protocol,
)
from protobench.infrastructure.simulator_net import Server, pty_pair, tcp_server
from protobench.infrastructure.transports.serial.backend import PySerialBackend
from protobench.infrastructure.transports.tcp.backend import TcpClientBackend
from protobench.infrastructure.transports.worker import ChannelWorker

LOCAL_HOST = "127.0.0.1"


def load_serial_module() -> ModuleType:
    return importlib.import_module("serial")


class ScaledClock:
    """Thread-safe monotonic clock advancing ``scale`` simulated ns per wall ns."""

    def __init__(self, scale: float = 150.0) -> None:
        if scale <= 0:
            raise ValueError("scale must be positive")
        self.scale = float(scale)
        self._wall0 = time.perf_counter_ns()
        self._mono0 = self._wall0

    def monotonic_ns(self) -> int:
        return self._mono0 + int((time.perf_counter_ns() - self._wall0) * self.scale)


class _TimerHandleImpl:
    def __init__(self, owner: MainTimer, key: int) -> None:
        self._owner = owner
        self._key = key

    def cancel(self) -> None:
        with self._owner.lock:
            self._owner.items.pop(self._key, None)


class MainTimer:
    """Thread-safe ``Timer`` driven synchronously by the caller via ``run_due``."""

    def __init__(self, clock: ScaledClock) -> None:
        self.clock = clock
        self.lock = threading.Lock()
        self.items: dict[int, tuple[int, Callable[[], None]]] = {}
        self._seq = 0

    def call_at(self, t_ns: int, cb: Callable[[], None]) -> TimerHandle:
        with self.lock:
            self._seq += 1
            key = self._seq
            self.items[key] = (t_ns, cb)
        return _TimerHandleImpl(self, key)

    def run_due(self) -> int:
        return _run_timer(self)

    def pending(self) -> int:
        with self.lock:
            return len(self.items)


class WorldServerLoop:
    """Background poll loop for a ``simulator_net.Server`` with bounded teardown."""

    def __init__(self, server: Server, name: str = "w30-sim-server") -> None:
        self.server = server
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self.joined = True

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.server.poll(0.01)
            except Exception:
                if self._stop.is_set():
                    return
                self._stop.wait(0.003)

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self.joined = not self._thread.is_alive()

    def __enter__(self) -> WorldServerLoop:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()


class _RealChannel:
    def __init__(
        self,
        session_id: str,
        protocol: Protocol,
        factory: Callable[[SessionDelivery], ChannelWorker],
        clock: ScaledClock,
        owner: str,
    ) -> None:
        self.session = ChannelSession(session_id, factory, clock)
        self.handle = ChannelSessionHandle(self.session, owner, protocol)
        self.clock = clock

    def pump(self) -> None:
        self.session.drain_control()
        self.session.drain_bulk(self.clock.monotonic_ns(), force=True)

    def open(self, timeout_s: float = 5.0) -> None:
        self.session.open()
        deadline = time.perf_counter() + timeout_s
        waiter = threading.Event()
        while time.perf_counter() < deadline:
            self.pump()
            if self.session.state.value == "open":
                return
            waiter.wait(0.002)
        raise TimeoutError(f"session {self.session.session_id} failed to open")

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
        waiter = threading.Event()
        while time.perf_counter() < deadline:
            self.pump()
            if self.session.state.value in ("closed", "failed", "stuck"):
                break
            waiter.wait(0.003)
        self.pump()


class WorldTcpPtyRig:
    """One shared world: thermostat over real TCP, photometer over real Serial PTY."""

    def __init__(
        self,
        world: SimulatorWorld | None = None,
        *,
        config: WorldConfig | None = None,
        scale: float = 150.0,
    ) -> None:
        self.clock = ScaledClock(scale)
        self.timer = MainTimer(self.clock)
        cfg = config or WorldConfig(
            start_temp_c=20.0,
            tau_s=2.5,
            measurement_delay_ms=1,
            thermostat_reply_delay_ms=2,
            seed=42,
        )
        self.world = world or SimulatorWorld(cfg, clock=self.clock)
        self.th_protocol = thermostat_protocol()
        self.ph_protocol = photometer_protocol()
        self.th_device = WorldDevice(
            self.world,
            self.th_protocol,
            kind="thermostat",
            clock=self.clock,
            reply_delay_ns=2_000_000,
        )
        self.ph_device = WorldDevice(
            self.world,
            self.ph_protocol,
            kind="photometer",
            clock=self.clock,
            reply_delay_ns=2_000_000,
            measurement_delay_ns=1_000_000,
        )
        self.th_handle: ChannelSessionHandle | None = None
        self.ph_handle: ChannelSessionHandle | None = None
        self._stack: ExitStack | None = None
        self._channels: list[_RealChannel] = []
        self.sessions: dict[str, ChannelSession] = {}
        self._loops: list[WorldServerLoop] = []
        self.server_tcp: Server | None = None
        self.server_pty: Server | None = None
        self.tcp_port = 0
        self.serial_path = ""
        self.closed = False
        self.opened = False

    def open(self) -> WorldTcpPtyRig:
        if self.opened:
            return self
        stack = ExitStack()
        self._stack = stack
        try:
            srv_tcp = stack.enter_context(tcp_server(self.th_device, faults=Faults()))
            srv_pty = stack.enter_context(pty_pair(self.ph_device, faults=Faults()))
            self.server_tcp = srv_tcp
            self.server_pty = srv_pty
            self.tcp_port = srv_tcp.port
            self.serial_path = srv_pty.path
            loop_tcp = WorldServerLoop(srv_tcp, "w30-s9-tcp")
            self._loops.append(loop_tcp)
            loop_tcp.start()

            th_ch = self._make_tcp_channel("w30s9_th", self.th_protocol, srv_tcp.port)
            self._channels.append(th_ch)
            th_ch.open()
            self.th_handle = th_ch.handle
            self.sessions[th_ch.session.session_id] = th_ch.session

            ph_ch = self._make_serial_channel("w30s9_ph", self.ph_protocol, srv_pty.path)
            self._channels.append(ph_ch)
            ph_ch.open()
            self.ph_handle = ph_ch.handle
            self.sessions[ph_ch.session.session_id] = ph_ch.session
            loop_pty = WorldServerLoop(srv_pty, "w30-s9-pty")
            self._loops.append(loop_pty)
            loop_pty.start()
            self.opened = True
            return self
        except BaseException:
            self.close()
            raise

    def _make_tcp_channel(self, session_id: str, protocol: Protocol, port: int) -> _RealChannel:
        clock = self.clock

        def factory(delivery: SessionDelivery) -> ChannelWorker:
            return ChannelWorker(
                lambda: TcpClientBackend(
                    TcpSettings(port=port, host=LOCAL_HOST), platform=sys.platform
                ),
                delivery,
                clock,
                read_quantum_s=0.002,
            )

        return _RealChannel(session_id, protocol, factory, clock, "w30-s9")

    def _make_serial_channel(self, session_id: str, protocol: Protocol, path: str) -> _RealChannel:
        clock = self.clock

        def factory(delivery: SessionDelivery) -> ChannelWorker:
            return ChannelWorker(
                lambda: PySerialBackend(
                    SerialSettings(
                        port=path,
                        exclusive=False,
                        read_timeout_ms=50,
                        write_timeout_ms=1000,
                    ),
                    load_serial_module,
                    platform=sys.platform,
                ),
                delivery,
                clock,
                read_quantum_s=0.002,
            )

        return _RealChannel(session_id, protocol, factory, clock, "w30-s9")

    def pump(self) -> None:
        for ch in self._channels:
            ch.pump()
        _run_timer(self.timer)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        for ch in self._channels:
            ch.close()
        for loop in self._loops:
            loop.stop()
        if self._stack is not None:
            self._stack.close()
        self._loops.clear()
        self._channels.clear()

    def __enter__(self) -> WorldTcpPtyRig:
        return self.open()

    def __exit__(self, *_exc: object) -> None:
        self.close()


class WorldTcpRig:
    """Multiple real-TCP ``ChannelSession`` handles backed by world devices."""

    def __init__(self, *, scale: float = 1.0, owner: str = "w30-tcp") -> None:
        self.clock = ScaledClock(scale)
        self.timer = MainTimer(self.clock)
        self.owner = owner
        self._entries: list[tuple[_RealChannel, WorldServerLoop, Device]] = []
        self.sessions: dict[str, ChannelSession] = {}
        self._stack = ExitStack()
        self.closed = False

    def add_session(
        self, session_id: str, device: Device, protocol: Protocol
    ) -> ChannelSessionHandle:
        srv = self._stack.enter_context(tcp_server(device, faults=Faults()))
        loop = WorldServerLoop(srv, f"w30-tcp-{session_id}")
        loop.start()
        ch = self._make_channel(session_id, protocol, srv.port)
        self._entries.append((ch, loop, device))
        self.sessions[session_id] = ch.session
        return ch.handle

    def _make_channel(self, session_id: str, protocol: Protocol, port: int) -> _RealChannel:
        clock = self.clock

        def factory(delivery: SessionDelivery) -> ChannelWorker:
            return ChannelWorker(
                lambda: TcpClientBackend(
                    TcpSettings(port=port, host=LOCAL_HOST), platform=sys.platform
                ),
                delivery,
                clock,
                read_quantum_s=0.002,
            )

        return _RealChannel(session_id, protocol, factory, clock, self.owner)

    def open(self) -> None:
        try:
            for ch, _loop, _dev in self._entries:
                ch.open()
        except BaseException:
            self.close()
            raise

    def pump(self) -> None:
        for ch, _loop, _dev in self._entries:
            ch.pump()
        _run_timer(self.timer)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        for ch, _loop, _dev in reversed(self._entries):
            ch.close()
        for _ch, loop, _dev in reversed(self._entries):
            loop.stop()
        self._stack.close()


def _run_timer(timer: MainTimer) -> int:
    now = timer.clock.monotonic_ns()
    with timer.lock:
        keys = sorted(k for k, (t, _cb) in timer.items.items() if t <= now)
        cbs = [timer.items.pop(k)[1] for k in keys if k in timer.items]
    for cb in cbs:
        cb()
    return len(cbs)
