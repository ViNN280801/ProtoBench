"""Loopback TCP photometer simulator for the built-in UX35 example.

Binds literal 127.0.0.1 on an ephemeral port and pumps the shared simulator
``Server`` on a daemon thread. Device replies use link elapsed time (no external
world scheduler is required for photometer commands). Cross-platform: TCP only.
"""

from __future__ import annotations

import threading
from contextlib import AbstractContextManager

from protobench.domain.simulator import Faults
from protobench.domain.simulator.world import SimulatorWorld, WorldConfig
from protobench.domain.simulator.world_devices import WorldDevice
from protobench.domain.simulator.world_protocol import photometer_protocol
from protobench.infrastructure.simulator_net import Server, tcp_server

LOCAL_HOST = "127.0.0.1"


class PhotometerExampleServer:
    """Self-contained TCP simulator endpoint with idempotent start and close."""

    def __init__(
        self,
        *,
        reply_delay_ms: int = 5,
        measurement_delay_ms: int = 5,
        noise: float = 0.0,
    ) -> None:
        if reply_delay_ms < 0:
            raise ValueError("reply delay must be non-negative")
        self.world = SimulatorWorld(
            WorldConfig(
                photometer_noise=noise,
                measurement_delay_ms=measurement_delay_ms,
                thermostat_noise_c=0.0,
            ),
            seed=42,
        )
        self.protocol = photometer_protocol()
        self.device = WorldDevice(
            self.world,
            self.protocol,
            kind="photometer",
            reply_delay_ns=reply_delay_ms * 1_000_000,
            measurement_delay_ns=measurement_delay_ms * 1_000_000,
        )
        self.port = 0
        self.closed = False
        self.joined = True
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._cm: AbstractContextManager[Server] | None = None

    @property
    def thread(self) -> threading.Thread | None:
        with self._lock:
            return self._thread

    @property
    def lamp_on(self) -> bool:
        return self.device.lamp_on

    def command_names(self) -> tuple[str, ...]:
        return tuple(self.device.command_log)

    def start(self) -> None:
        """Bind 127.0.0.1:0 and start the pump thread (repeated calls are no-ops)."""
        with self._lock:
            if self.closed:
                raise RuntimeError("photometer simulator is closed")
            if self._cm is not None:
                return
            cm = tcp_server(self.device, faults=Faults(), host=LOCAL_HOST)
            server = cm.__enter__()
            self._cm = cm
            self.port = server.port
            self._stop.clear()
            self.joined = False
            thread = threading.Thread(
                target=self._serve,
                args=(server,),
                name="ux35-photometer-server",
                daemon=True,
            )
            self._thread = thread
            try:
                thread.start()
            except BaseException:
                self._cm = None
                self._thread = None
                self.closed = True
                self._stop.set()
                cm.__exit__(None, None, None)
                raise

    def _serve(self, server: Server) -> None:
        while not self._stop.is_set():
            try:
                server.poll(0.01)
            except Exception:
                if self._stop.is_set():
                    break
                self._stop.wait(0.002)

    def close(self) -> None:
        """Stop polling, join the thread with a timeout and release the sockets."""
        with self._lock:
            thread = self._thread
            cm = self._cm
            self._cm = None
            self.closed = True
            self._stop.set()
        current = threading.current_thread()
        if thread is not None and thread is not current and thread.is_alive():
            thread.join(timeout=3.0)
        if cm is not None:
            cm.__exit__(None, None, None)
        if thread is not None and thread is not current and thread.is_alive():
            thread.join(timeout=1.0)
        with self._lock:
            self.joined = thread is None or not thread.is_alive()

    def __enter__(self) -> PhotometerExampleServer:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()
