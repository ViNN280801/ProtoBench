"""Programmatic partial-frame streams for the A1 hostile-device memory finding."""

from __future__ import annotations

import queue
import threading

from protobench.application.transport.delivery import SessionDelivery
from protobench.domain.transport import Chunk, ControlOp
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.infrastructure.transports.worker import ChannelWorker

CHUNK_BYTES = 65536
CHUNK_COUNT = 256


class PartialChunkBackend:
    """Backend delivering bounded partial frame chunks plus queued follow-up chunks."""

    def __init__(self) -> None:
        self.emitted = 0
        self._stop = threading.Event()
        self._queued: queue.Queue[Chunk] = queue.Queue()

    def open(self) -> None:
        return None

    def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
        if self._stop.is_set():
            return None
        try:
            item = self._queued.get_nowait()
        except queue.Empty:
            item = None
        if item is not None:
            self.emitted += 1
            return item
        if self.emitted < CHUNK_COUNT:
            self.emitted += 1
            return Chunk(b"A" * min(CHUNK_BYTES, max_bytes), False)
        self._stop.wait(min(max(timeout_s, 0.001), 0.02))
        return None

    def push_chunk(self, data: bytes, frame_complete: bool = True) -> None:
        self._queued.put(Chunk(data, frame_complete))

    def write(self, data: bytes, timeout_s: float) -> int:
        return len(data)

    def control(self, op: ControlOp) -> None:
        return None

    def cancel(self) -> None:
        self._stop.set()

    def close(self) -> None:
        self._stop.set()


def make_partial_worker(
    backend: PartialChunkBackend,
) -> tuple[ChannelWorker, SessionDelivery]:
    delivery = SessionDelivery(lambda _lane: None)
    worker = ChannelWorker(lambda: backend, delivery, PerfCounterClock())
    return worker, delivery
