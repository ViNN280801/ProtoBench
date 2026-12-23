"""Real-time, single-peer local endpoints for the byte simulator.

Drive poll() from the host I/O loop, outside the GUI thread. One call takes
at most one input and one output. Streams carry byte chunks, not commands.
A UDP endpoint belongs to its first peer for its lifetime, including while a
delayed response is outstanding. TCP accepts a new client after a disconnect.
"""

from __future__ import annotations

import math
import os
import select
import socket
import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import cast

from protobench.domain.network import MAX_DATAGRAM
from protobench.domain.simulator import Device, Faults, Link
from protobench.domain.simulator.device import Outage
from protobench.infrastructure.transports.clock import PerfCounterClock

_DEFAULT = Faults()

_LOCAL = "127.0.0.1"
_PACKET = MAX_DATAGRAM
_SECOND = 1_000_000_000


class Server:
    def __init__(
        self,
        device: Device,
        faults: Faults,
        endpoint: socket.socket | int,
        *,
        datagram: bool = False,
        path: str = "",
    ) -> None:
        if datagram:
            device.validate_datagram()
        else:
            device.validate_stream()
        self.device = device
        self.path = path
        self.port = 0
        if isinstance(endpoint, socket.socket):
            try:
                address = endpoint.getsockname()
            except OSError as exc:
                raise ValueError("unbound simulator socket") from exc
            if endpoint.family != socket.AF_INET or address[0] != _LOCAL:
                raise ValueError("simulator requires literal IPv4 loopback")
            self.port = int(address[1])
        self._clock = PerfCounterClock()
        self._link = Link(device, faults)
        self._endpoint = endpoint
        self._wire: socket.socket | int | None = None
        self._datagram = datagram
        self._pending: bytes | None = None
        self._pending_reset_count = device.reset_count
        self._peer: tuple[str, int] | None = None
        self._start: int | None = None
        self._closed = False
        self._reopening = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._link.close()
        if isinstance(self._wire, socket.socket):
            self._wire.close()
        if isinstance(self._endpoint, socket.socket):
            self._endpoint.close()
        else:
            os.close(self._endpoint)

    def _elapsed(self) -> int:
        assert self._start is not None
        return self._clock.monotonic_ns() - self._start

    def _attach(self, deadline: int) -> bool:
        sock = self._endpoint
        initial: bytes | None = None
        if isinstance(sock, int):
            self._wire = sock
        else:
            if not self._ready(sock, deadline):
                return False
            if self._datagram:
                initial, peer = sock.recvfrom(_PACKET)
                if peer[0] != _LOCAL:
                    return False
                self._peer = peer
                self._wire = sock
            else:
                client, peer = sock.accept()
                if peer[0] != _LOCAL:
                    client.close()
                    return False
                self._wire = client
                client.setblocking(False)
        if self._start is None:
            self._start = self._clock.monotonic_ns()
            self.device.attach_clock(self._clock.monotonic_ns, self._start)
        self._link.open(self._elapsed())
        if initial is not None:
            self._link.write(initial, self._elapsed())
        return True

    def _remaining(self, deadline: int) -> float:
        return max(0, deadline - self._clock.monotonic_ns()) / _SECOND

    def _ready(self, wire: socket.socket | int, deadline: int, *, write: bool = False) -> bool:
        # Winsock can return just before the requested time. Recompute the
        # remaining interval, never extend the deadline or spin unboundedly.
        readers = [] if write else [wire]
        writers = [wire] if write else []
        for _ in range(8):
            wait_s = self._remaining(deadline)
            ready, writable, _ = select.select(readers, writers, [], wait_s)
            if ready or writable:
                return True
            if not wait_s or self._clock.monotonic_ns() >= deadline:
                break
        return False

    def _receive(self, wire: socket.socket | int) -> None:
        if isinstance(wire, int):
            data = os.read(wire, _PACKET)
        elif self._datagram:
            # A connect() can leave packets from another sender in the OS queue.
            data, peer = wire.recvfrom(_PACKET)
            if peer != self._peer:
                return
        else:
            data = wire.recv(_PACKET)
        if not data and not self._datagram:
            raise ConnectionError("peer closed")
        self._link.write(data, self._elapsed(), stream=not self._datagram)

    def _produce(self) -> None:
        self._pending_reset_count = self.device.reset_count
        item = self._link.read(_PACKET, self._elapsed())
        if item is not None:
            self._pending = item.data

    def _pending_output(self) -> bytes | None:
        # A blocked write or the tail of a short write has already left
        # the device queue. Reset invalidates those bytes too.
        if self._pending_reset_count != self.device.reset_count:
            self._pending = None
        return self._pending

    def _wait_deadline(self, deadline: int) -> int:
        wake = self._link.wake_ns
        if wake is None:
            return deadline
        assert self._start is not None
        return min(deadline, self._start + wake)

    def _send(self, wire: socket.socket | int, deadline: int) -> bool:
        if self._pending is None:
            return False
        # After a successful read the remaining wake-up is the scheduled
        # link drop. It takes precedence even if the wire stays congested.
        self._link.check_link(self._elapsed())
        writable = self._ready(wire, self._wait_deadline(deadline), write=True)
        self._link.check_link(self._elapsed())
        data = self._pending_output()
        if not writable or data is None:
            return False
        if isinstance(wire, int):
            count = os.write(wire, data)
        elif self._peer is not None:
            count = wire.sendto(data, self._peer)
        else:
            count = wire.send(data)
        if (count == 0 and data) or (self._datagram and count != len(data)):
            raise ConnectionError("incomplete simulator write")
        self._pending = None if count == len(data) else data[count:]
        return True

    def poll(self, timeout_s: float = 0) -> bool:
        """Return whether data moved. TCP stays available for reconnect."""
        if self._closed:
            raise ConnectionError("closed simulator")
        if not math.isfinite(timeout_s) or not 0 <= timeout_s <= 60:
            raise ValueError("invalid polling deadline")
        deadline = self._clock.monotonic_ns() + round(timeout_s * _SECOND)
        try:
            return self._exchange(deadline)
        except BlockingIOError:
            return False
        except (OSError, BufferError) as exc:
            self._pending = None
            if isinstance(self._wire, socket.socket) and not self._datagram:
                self._wire.close()
                self._wire = None
                self._link.close()
            elif isinstance(exc, Outage):
                # A virtual outage must not invalidate a PTY or free the UDP
                # port. The same peer can resume on the next poll after recovery.
                self._link.close()
                self._reopening = True
            else:
                self.close()
            raise

    def _exchange(self, deadline: int) -> bool:
        received = False
        if self._wire is None:
            if not self._attach(deadline):
                return False
            received = self._datagram
        wire = self._wire
        assert wire is not None
        if self._reopening:
            self._link.open(self._elapsed())
            self._reopening = False
        # A terminal device may reject all further commands as soon as the
        # last response is generated. Commit its remaining bytes first.
        if self._pending_output() is not None:
            return self._send(wire, deadline)
        # Check input before generating each new reply, even during a flood.
        if not received and self._ready(wire, self._clock.monotonic_ns()):
            self._receive(wire)
            received = True
        self._produce()
        if self._pending is None and not received:
            wake = self._link.wake_ns
            if self._ready(wire, self._wait_deadline(deadline)):
                self._receive(wire)
                received = True
            if received or (wake is not None and self._elapsed() >= wake):
                self._produce()
        return self._send(wire, deadline) or received


@contextmanager
def _network(device: Device, faults: Faults, host: str, datagram: bool) -> Generator[Server]:
    if host != _LOCAL:
        raise ValueError("simulator requires literal IPv4 loopback")
    kind = socket.SOCK_DGRAM if datagram else socket.SOCK_STREAM
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind((_LOCAL, 0))
        sock.setblocking(False)
        if not datagram:
            sock.listen(1)
        server = Server(device, faults, sock, datagram=datagram)
        try:
            yield server
        finally:
            server.close()


@contextmanager
def tcp_server(
    device: Device, *, faults: Faults = _DEFAULT, host: str = _LOCAL
) -> Generator[Server]:
    with _network(device, faults, host, False) as server:
        yield server


@contextmanager
def udp_server(
    device: Device, *, faults: Faults = _DEFAULT, host: str = _LOCAL
) -> Generator[Server]:
    with _network(device, faults, host, True) as server:
        yield server


def _supports_pty() -> bool:
    return sys.platform in ("darwin", "linux") and hasattr(os, "openpty")


@contextmanager
def pty_pair(device: Device, *, faults: Faults = _DEFAULT) -> Generator[Server]:
    """Open the slave path with the native serial backend before polling."""
    if not _supports_pty():
        raise NotImplementedError("no POSIX PTY")
    open_pair = cast(Callable[[], tuple[int, int]], getattr(os, "openpty", None))
    tty_name = cast(Callable[[int], str], getattr(os, "ttyname", None))
    master, slave = open_pair()
    try:
        try:
            os.set_blocking(master, False)
            path = tty_name(slave)
            server = Server(device, faults, master, path=path)
        except BaseException:
            os.close(master)
            raise
        try:
            yield server
        finally:
            server.close()
    finally:
        os.close(slave)
