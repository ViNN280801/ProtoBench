"""Session-local, bounded exchange. No Qt, file access or rendering on the producer."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, UTC
from threading import Lock
import time
from sys import getsizeof
from typing import Protocol

from protobench.domain.devices import ChannelKind
from protobench.domain.transport import (
    Rx,
    Tx,
    SessionEvent,
    StateChanged,
    ChannelError,
    TransactionDone,
    TxStatus,
)

MIB = 1024 * 1024
FORMATS = ("txt", "csv", "jsonl", "bin", "pcapng")
VIEWS = ("hex", "ascii", "mixed", "decimal", "binary")
TIMES = ("absolute", "relative", "delta")


def display_bytes(raw: bytes, mode: str) -> str:
    if mode == "hex":
        return raw.hex(" ").upper()
    if mode in ("ascii", "mixed"):
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in raw)
        return text if mode == "ascii" else raw.hex(" ").upper() + "  |" + text + "|"
    return " ".join(format(b, "08b" if mode == "binary" else "d") for b in raw)


@dataclass(frozen=True, slots=True)
class Record:
    session: str
    seq: int
    mono_ns: int
    wall_ns: int
    channel: ChannelKind
    direction: str
    raw: bytes = b""
    peer: str = ""
    local: str = ""
    tx_ref: int | None = None
    event: str = ""
    args: tuple[tuple[str, str], ...] = ()
    error: bool = False
    tls: bool = False
    elapsed: int = 0
    delta: int = 0

    @property
    def memory_cost(self) -> int:
        """Conservative retained size including allocator rounding and deque slots.

        Count record-specific variable data even when shared with another record.
        Session, enum, direction and bool references point to per-log or static objects.
        """
        size = getsizeof(self) + 64 + getsizeof(self.raw)
        size += sum(
            getsizeof(v)
            for v in (self.seq, self.mono_ns, self.wall_ns, self.elapsed, self.delta, self.tx_ref)
        )
        for text in (self.peer, self.local, self.event):
            if text:
                size += getsizeof(text) + 16
        if self.args:
            size += getsizeof(self.args)
            for pair in self.args:
                size += getsizeof(pair) + getsizeof(pair[0]) + getsizeof(pair[1]) + 48
        return size

    @property
    def kind(self) -> str:
        if self.event:
            return "event"
        return "datagram" if self.channel is ChannelKind.UDP else "chunk"

    def stamp(self, mode: str, precision: int = 6) -> str:
        ns = {"relative": self.elapsed, "delta": self.delta, "absolute": self.wall_ns}[mode]
        secs, frac = divmod(abs(ns), 1_000_000_000)
        base = (
            datetime.fromtimestamp(secs, UTC).strftime("%H:%M:%S")
            if mode == "absolute"
            else str(secs)
        )
        return (
            ("-" if ns < 0 else "") + base + (f".{frac:09}"[: precision + 1] if precision else "")
        )


@dataclass(frozen=True, slots=True)
class Totals:
    rx_bytes: int = 0
    tx_bytes: int = 0
    rx_frames: int = 0
    tx_frames: int = 0
    errors: int = 0
    timeouts: int = 0


@dataclass(frozen=True, slots=True)
class Batch:
    records: tuple[Record, ...]
    first: int
    last: int
    lost: int


@dataclass(frozen=True, slots=True)
class Progress:
    state: str = "starting"
    confirmed: int = 0
    segment: int = 0


class Sink(Protocol):
    @property
    def progress(self) -> Progress: ...
    def offer(self, record: Record) -> None: ...
    def stop(self) -> None: ...
    def wait(self, timeout: float) -> bool: ...


@dataclass(frozen=True, slots=True)
class Capture:
    folder: str
    session: str
    fmt: str
    view: str = "hex"
    clock: str = "absolute"
    precision: int = 6
    tls: bool = False
    segment_bytes: int = 64 * MIB
    segments: int = 10
    queue_bytes: int = 16 * MIB
    channel: ChannelKind = ChannelKind.SERIAL
    snapshot: tuple[Record, ...] | None = None


type CaptureFactory = Callable[[Capture], Sink]


class Exchange:
    """One ring. Append/evict amortized O(1), reader work O(new rows), O(limit) storage."""

    def __init__(self, session: str, limit: int = 200_000, budget: int = 64 * MIB) -> None:
        self.session = session
        self.channel = ChannelKind.SERIAL
        self.tls = False
        self._ring: deque[Record] = deque()
        self._lock = Lock()
        self._limit = limit
        self._budget = budget
        self._bytes = 0
        self._lost = 0
        self._seq = 0
        self._start: int | None = None
        self._previous = 0
        self.stats: Totals = Totals()
        self._sinks: dict[str, Sink] = {}

    def configure(self, channel: ChannelKind, tls: bool) -> None:
        with self._lock:
            self.channel, self.tls = channel, tls

    def set_sink(self, fmt: str, sink: Sink) -> None:
        with self._lock:
            self._sinks[fmt] = sink

    def post(self, event: SessionEvent) -> None:
        """Invoked in the worker before the split into control and display queues."""
        with self._lock:
            record = self._record(event)
            if record is None:
                return
            self._seq += 1
            if self._start is None:
                self._start = self._previous = record.mono_ns
            record = replace(
                record, elapsed=record.mono_ns - self._start, delta=record.mono_ns - self._previous
            )
            self._previous = record.mono_ns
            for sink in self._sinks.values():
                sink.offer(record)
            self._ring.append(record)
            self._bytes += record.memory_cost
            self._trim()

    def _record(self, event: SessionEvent) -> Record | None:
        now = time.monotonic_ns()
        ns = (
            event.t_ns
            if isinstance(event, (Rx, Tx, ChannelError)) and event.t_ns is not None
            else now
        )
        base = (self.session, self._seq + 1, ns, time.time_ns() - (now - ns), self.channel)
        s = self.stats
        if isinstance(event, Rx):
            self.stats = replace(
                s, rx_bytes=s.rx_bytes + len(event.data), rx_frames=s.rx_frames + 1
            )
            return Record(
                *base, "rx", event.data, event.peer, event.local, event.matched_tx_id, tls=self.tls
            )
        if isinstance(event, Tx):
            self.stats = replace(
                s, tx_bytes=s.tx_bytes + len(event.data), tx_frames=s.tx_frames + 1
            )
            return Record(
                *base, "tx", event.data, event.peer, event.local, event.tx_id, tls=self.tls
            )
        if isinstance(event, StateChanged):
            return Record(*base, "event", event=f"channel.state.{event.state.value}")
        if isinstance(event, ChannelError):
            self.stats = replace(s, errors=s.errors + 1)
            return Record(*base, "event", event=event.code, args=event.args, error=True)
        if isinstance(event, TransactionDone) and event.status is TxStatus.TIMEOUT:
            self.stats = replace(s, timeouts=s.timeouts + 1)
            return Record(*base, "event", tx_ref=event.tx_id, event="monitor.timeout", error=True)
        return None

    def _trim(self) -> None:
        while len(self._ring) > self._limit or self._bytes > self._budget:
            self._bytes -= self._ring.popleft().memory_cost
            self._lost += 1

    def resize(self, limit: int) -> None:
        with self._lock:
            self._limit = max(1, limit)
            self._trim()

    def since(self, after: int) -> Batch:
        with self._lock:
            rows: list[Record] = []
            for r in reversed(self._ring):
                if r.seq <= after:
                    break
                rows.append(r)
            first = self._seq - len(self._ring) + 1
            return Batch(tuple(reversed(rows)), first, self._seq, self._lost)

    def clear(self) -> None:
        with self._lock:
            self._ring.clear()
            self._lost = self._bytes = 0

    def reset_stats(self) -> None:
        with self._lock:
            self.stats = Totals()
