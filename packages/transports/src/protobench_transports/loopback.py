"""A worker-free Backend for sessions sharing one virtual scheduler."""

from __future__ import annotations

import math
from threading import Event

from protobench_transports.simulator.device import Device, Faults, Link
from protobench_transports.simulator.scheduler import MAX_EVENTS, Scheduler
from protobench_transports.transport import Chunk, ControlOp

_DEFAULT = Faults()


def _duration(timeout_s: float) -> int:
    if not math.isfinite(timeout_s) or timeout_s < 0:
        raise ValueError("invalid timeout")
    return round(timeout_s * 1_000_000_000)


class LoopbackBackend:
    def __init__(self, device: Device, scheduler: Scheduler, faults: Faults = _DEFAULT) -> None:
        self._link = Link(device, faults)
        self._scheduler = scheduler
        self._origin: int | None = None
        self._cancelled = Event()

    def open(self) -> None:
        now = self._scheduler.monotonic_ns()
        if self._origin is None:
            self._origin = now
            self._link.device.attach_clock(self._scheduler.monotonic_ns, now)
        self._link.open(now - self._origin)
        self._cancelled.clear()

    def _elapsed(self) -> int:
        if self._origin is None:
            raise ConnectionError("not open")
        if self._cancelled.is_set():
            raise InterruptedError
        return self._scheduler.monotonic_ns() - self._origin

    def write(self, data: bytes, timeout_s: float) -> int:
        # Raw sends without a deadline pass +inf. No virtual wait is needed to write.
        if timeout_s != math.inf:
            _duration(timeout_s)
        return self._link.write(data, self._elapsed())

    def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
        deadline = self._scheduler.monotonic_ns() + _duration(timeout_s)
        budget = MAX_EVENTS
        for _ in range(MAX_EVENTS + 1):
            elapsed = self._elapsed()
            item = self._link.read(max_bytes, elapsed)
            now = self._scheduler.monotonic_ns()
            if item is not None or now >= deadline:
                return item
            wake = self._scheduler.next_time(deadline)
            if self._link.wake_ns is not None:
                wake = min(wake, now + self._link.wake_ns - elapsed)
            budget = self._scheduler.dispatch_until(wake, budget)
        raise RuntimeError("virtual wait budget exhausted")

    def control(self, op: ControlOp) -> None:
        raise NotImplementedError("no modem lines")

    def cancel(self) -> None:
        self._cancelled.set()

    def close(self) -> None:
        self._link.close()
        self._cancelled.clear()
