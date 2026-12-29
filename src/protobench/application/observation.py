"""Read-only views of a device and its exchange history."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Protocol

from protobench.application.exchange import MIB, Record, Sink


@dataclass(frozen=True, slots=True)
class Source:
    session: str
    name: str
    manufacturer: str = ""
    model: str = ""
    vid: str = ""
    pid: str = ""
    serial: str = ""
    address: str = ""
    protocol: str = ""
    origin: str = ""
    coverage: str = ""

    @property
    def identity(self) -> tuple[str, ...]:
        return self.session, self.address, self.vid, self.pid, self.serial


@dataclass(frozen=True, slots=True)
class Trace:
    source: Source
    records: tuple[Record, ...]
    incomplete: bool = False
    filtered: bool = False
    lost: int = 0


class ReadOnlyExchange(Protocol):
    def observe(self, receive: Callable[[Record], None]) -> Callable[[], None]: ...


class Recorder(Sink, Protocol):
    def annotate(self, record: Record) -> None: ...

    @property
    def lost(self) -> int: ...


@dataclass(frozen=True, slots=True)
class TraceFiles:
    read: Callable[[Path, Callable[[], bool]], Trace]
    export: Callable[[Path, Trace], None]
    writer: Callable[[Path, Source, int, int], Recorder]


@dataclass(slots=True)
class _Pending:
    row: Record
    cost: int


class LiveFeed:
    """Archive every event before applying independent limits to the display queue."""

    def __init__(
        self, log: ReadOnlyExchange, *, queue_rows: int = 8192, queue_bytes: int = 16 * MIB
    ) -> None:
        self._lock = Lock()
        self._queue: deque[_Pending] = deque()
        self._queued_rx: dict[int, _Pending] = {}
        self._max_rows = queue_rows
        self._budget = queue_bytes
        self._cost = 0
        self._writer: Recorder | None = None
        self._first: int | None = None
        self._updates: dict[int, Record] = {}
        self.lost = self.received = 0
        self.failed = self.ended = False
        self.incomplete = False
        self._detach = log.observe(self._accept)

    def record(self, writer: Recorder) -> bool:
        with self._lock:
            if self.ended or self._writer is not None:
                return False
            self._writer = writer
            self.failed = False
            return True

    def _finish(self) -> None:
        if self._writer is not None:
            writer, self._writer = self._writer, None
            writer.stop()

    def stop_recording(self) -> None:
        with self._lock:
            self._finish()

    def _annotate(self, row: Record) -> None:
        if self._first is None or row.seq < self._first:
            return
        if self._writer:
            try:
                self._writer.annotate(row)
            except OSError:
                self.failed = True
                self._finish()
        # Replace an unconsumed reply in place. Only previously drained rows need patches.
        pending = self._queued_rx.get(row.seq)
        if pending is not None:
            size = row.memory_cost
            if self._cost - pending.cost + size <= self._budget:
                self._cost += size - pending.cost
                pending.row, pending.cost = row, size
            else:
                self.incomplete = True
            return
        previous = self._updates.get(row.seq)
        cost = row.memory_cost - (previous.memory_cost if previous else 0)
        if self._cost + cost <= self._budget and (previous or len(self._updates) < self._max_rows):
            self._updates[row.seq] = row
            self._cost += cost
        else:
            self.incomplete = True

    def _accept(self, row: Record) -> None:
        with self._lock:
            if self.ended:
                return
            if row.frames:
                self._annotate(row)
                return
            if self._first is None:
                self._first = row.seq
            self.received += 1
            if row.event in ("observation.lost", "observation.interrupted"):
                self.incomplete = True
            if self._writer is not None:
                try:
                    self._writer.offer(row)
                except OSError:
                    self.failed = True
                    self._finish()
            cost = row.memory_cost
            pending = _Pending(row, cost)
            self._queue.append(pending)
            if row.direction == "rx":
                self._queued_rx[row.seq] = pending
            self._cost += cost
            while self._queue and (len(self._queue) > self._max_rows or self._cost > self._budget):
                first = self._queue.popleft()
                self._cost -= first.cost
                if self._queued_rx.get(first.row.seq) is first:
                    del self._queued_rx[first.row.seq]
                self.lost += 1
            if row.event.startswith("channel.state.") and row.event not in (
                "channel.state.open",
                "channel.state.opening",
            ):
                self.ended = True
                self._finish()

    def drain(self) -> tuple[Record, ...]:
        return self.take()[0]

    def take(self) -> tuple[tuple[Record, ...], dict[int, Record]]:
        with self._lock:
            pending, self._queue = self._queue, deque()
            self._queued_rx.clear()
            updates, self._updates = self._updates, {}
            self._cost = 0
        return tuple(item.row for item in pending), updates

    def close(self) -> None:
        self._detach()
        with self._lock:
            self.ended = True
            self._finish()
