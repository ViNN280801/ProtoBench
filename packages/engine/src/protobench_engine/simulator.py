"""Run a simulated device under the same real-time worker as a physical channel."""

from collections.abc import Callable
from threading import Event

from protobench_engine.delivery import SessionDelivery
from protobench_engine.session import ChannelSession
from protobench_engine.worker import ChannelWorker
from protobench_transports.clock import PerfCounterClock
from protobench_transports.ports import Clock
from protobench_transports.simulator import Device, Echo, Faults, Link
from protobench_transports.transport import Chunk, ControlOp

_NO_FAULTS = Faults()


class _TimedLink:
    """Pace the simulator on the session clock so idle reads block until data or cancellation."""

    def __init__(self, device: Device, faults: Faults, clock: Clock) -> None:
        self._link = Link(device, faults)
        self._clock = clock
        self._origin_ns = clock.monotonic_ns()
        self._cancelled = Event()

    def open(self) -> None:
        self._link.device.attach_clock(self._clock.monotonic_ns, self._origin_ns)
        self._link.open(self._elapsed())

    def _elapsed(self) -> int:
        return self._clock.monotonic_ns() - self._origin_ns

    def write(self, data: bytes, timeout_s: float) -> int:
        return self._link.write(data, self._elapsed())

    def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
        now_ns = self._elapsed()
        item = self._link.read(max_bytes, now_ns)
        if item is not None or timeout_s <= 0:
            return item
        if self._link.wake_ns is not None:
            timeout_s = min(timeout_s, (self._link.wake_ns - now_ns) / 1_000_000_000)
        if self._cancelled.wait(timeout_s):
            return None
        return self._link.read(max_bytes, self._elapsed())

    def control(self, op: ControlOp) -> None:
        raise NotImplementedError("no modem lines")

    def cancel(self) -> None:
        self._cancelled.set()

    def close(self) -> None:
        self._link.close()


def make_loopback_session(
    session_id: str,
    device_factory: Callable[[], Device] = Echo,
    *,
    faults: Faults = _NO_FAULTS,
) -> ChannelSession:
    """Create a closed session. The worker builds a fresh device on each connection.

    The default device echoes each request. Install any observer before calling open(),
    then drain both delivery lanes on the session's owner thread.
    """
    clock = PerfCounterClock()

    def worker(delivery: SessionDelivery) -> ChannelWorker:
        return ChannelWorker(
            lambda: _TimedLink(device_factory(), faults, clock),
            delivery,
            clock,
            read_quantum_s=0.005,
        )

    return ChannelSession(session_id, worker, clock)
