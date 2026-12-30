"""Session-local, bounded exchange. No Qt, file access or rendering on the producer."""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, UTC
from threading import Lock
import time
from sys import getsizeof
from typing import TYPE_CHECKING, Protocol

from protobench_core import ChannelKind
from protobench_observation.events import (
    Frame,
    Rx,
    Tx,
    SessionEvent,
    StateChanged,
    ChannelState,
    ChannelError,
    TransactionDone,
    TxStatus,
)

if TYPE_CHECKING:
    from protobench_frames import BlockValue

MIB = 1024 * 1024
FORMATS = ("txt", "csv", "jsonl", "bin", "pcapng")
VIEWS = ("hex", "ascii", "mixed", "decimal", "binary")
TIMES = ("absolute", "relative", "delta")


def _decoded_cost(values: tuple[BlockValue, ...]) -> int:
    if not values:
        return 0
    size = getsizeof(values)
    for item in values:
        size += getsizeof(item) + getsizeof(item.raw) + 64
        size += getsizeof(item.id) + getsizeof(item.path) + getsizeof(item.kind) + 32
        if item.value is not item.raw:
            size += getsizeof(item.value)
        if item.unit:
            size += getsizeof(item.unit) + 16
    return size


def display_bytes(raw: bytes, mode: str) -> str:
    if mode == "hex":
        return raw.hex(" ").upper()
    if mode in ("ascii", "mixed"):
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in raw)
        return text if mode == "ascii" else raw.hex(" ").upper() + "  |" + text + "|"
    return " ".join(format(b, "08b" if mode == "binary" else "d") for b in raw)


@dataclass(frozen=True, slots=True)
class FrameDecode:
    command_id: str | None
    unsolicited: bool
    decoded: tuple[BlockValue, ...]
    problem: str = ""
    tx_id: int | None = None


# Includes the decoded-row index, its revision and the reference to the ring record.
_SIDE_TABLE_ROW_COST = 384


def _frame_decode_cost(entry: FrameDecode) -> int:
    size = getsizeof(entry) + _decoded_cost(entry.decoded) + 64
    if entry.command_id:
        size += getsizeof(entry.command_id) + 16
    if entry.problem:
        size += getsizeof(entry.problem) + 16
    return size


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
    command_id: str | None = None
    unsolicited: bool = False
    decoded: tuple[BlockValue, ...] = ()
    problem: str = ""
    frames: tuple[FrameDecode, ...] = ()

    @property
    def memory_cost(self) -> int:
        """Conservative retained size including allocator rounding and deque slots.

        Count record-specific variable data even when shared with another record.
        Session, enum, direction and bool references point to per-log or static objects.
        """
        size = getsizeof(self) + 32 + getsizeof(self.raw)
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
        if self.command_id:
            size += getsizeof(self.command_id) + 16
        if self.problem:
            size += getsizeof(self.problem) + 16
        size += _decoded_cost(self.decoded)
        if self.frames:
            size += getsizeof(self.frames) + sum(_frame_decode_cost(f) for f in self.frames)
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


@dataclass(slots=True)
class _DecodedRow:
    record: Record
    revision: int
    entries: list[FrameDecode]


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
    revision: int = 0
    updated: tuple[Record, ...] = ()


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
type _LegacyKey = tuple[bytes, int | None, str]
type _PendingReplies = Record | tuple[Record, Record] | deque[Record]


def _chunk_cost(chunk_id: int) -> int:
    # Ordered mapping slot, insertion order links and the retained integer key.
    return 128 + getsizeof(chunk_id)


class Exchange:
    """Bounded ring with amortized O(1) append and eviction per row."""

    def __init__(self, session: str, limit: int = 200_000, budget: int = 64 * MIB) -> None:
        self.session = session
        self.channel = ChannelKind.SERIAL
        self.tls = False
        self._ring: deque[Record] = deque()
        self._rx_pending: dict[_LegacyKey, _PendingReplies] = {}
        self._decoded: dict[int, _DecodedRow] = {}
        self._decoded_cost: dict[int, int] = {}
        self._chunk_seqs: OrderedDict[int, Record] = OrderedDict()
        self._chunk_bytes = 0
        self._revision = 0
        self._lock = Lock()
        self._limit = limit
        self._budget = budget
        self._bytes = 0
        self._lost = 0
        self._seq = 0
        self._start: int | None = None
        self._previous: int = 0
        self.stats: Totals = Totals()
        self._sinks: dict[str, Sink] = {}
        self._observers: set[Callable[[Record], None]] = set()

    def observe(self, receive: Callable[[Record], None]) -> Callable[[], None]:
        """Enqueue new physical events and later per-sequence frame annotations."""
        with self._lock:
            self._observers.add(receive)

        def detach() -> None:
            with self._lock:
                self._observers.discard(receive)

        return detach

    def configure(self, channel: ChannelKind, tls: bool) -> None:
        with self._lock:
            self.channel, self.tls = channel, tls

    def set_sink(self, fmt: str, sink: Sink) -> None:
        with self._lock:
            self._sinks[fmt] = sink

    def post(self, event: SessionEvent) -> None:
        """Invoked in the worker before the split into control and display queues."""
        with self._lock:
            if isinstance(event, Frame) and event.received is not None:
                self._post_frame(event)
                return
            record = self._record(event)
            if record is None:
                return
            if isinstance(event, StateChanged) and event.state is not ChannelState.OPEN:
                self._clear_pending()
            stored = self._append(record)
            # An oversized Rx can evict itself. Only retained rows can receive a frame.
            if isinstance(event, Rx) and self._ring:
                if event.chunk_id:
                    self._remember_chunk(event.chunk_id, stored)
                else:
                    self._remember_legacy(stored)

    def _remember_legacy(self, row: Record) -> None:
        # Most payloads occur once. Reserve a deque only for longer runs of equal keys.
        key = (row.raw, row.tx_ref, row.peer)
        pending = self._rx_pending.get(key)
        if pending is None:
            self._rx_pending[key] = row
        elif isinstance(pending, Record):
            self._rx_pending[key] = (pending, row)
        elif isinstance(pending, tuple):
            self._rx_pending[key] = deque((*pending, row))
        else:
            pending.append(row)

    def _take_legacy(self, key: _LegacyKey, *, evicted: Record | None = None) -> Record | None:
        pending = self._rx_pending.get(key)
        if pending is None:
            return None
        first = pending if isinstance(pending, Record) else pending[0]
        if evicted is not None and first is not evicted:
            return None
        # Reinsert with the next row's own bytes. Updating an equal dict key
        # in place would retain the original payload after its row was evicted.
        del self._rx_pending[key]
        if isinstance(pending, Record):
            return first
        if isinstance(pending, tuple):
            head = pending[1]
            rest: _PendingReplies = head
        else:
            pending.popleft()
            head = pending[0]
            rest = (head, pending[1]) if len(pending) == 2 else pending
        self._rx_pending[head.raw, head.tx_ref, head.peer] = rest
        return first

    def _remember_chunk(self, chunk_id: int, row: Record) -> None:
        # Order by the newest use of each id. Evicting a superseded row must
        # leave the newer mapping intact, even across a long decoding delay.
        if chunk_id in self._chunk_seqs:
            self._chunk_seqs.move_to_end(chunk_id)
        else:
            self._chunk_bytes += _chunk_cost(chunk_id)
        self._chunk_seqs[chunk_id] = row
        self._trim()

    def _clear_pending(self) -> None:
        self._rx_pending.clear()
        self._chunk_seqs.clear()
        self._chunk_bytes = 0

    def _append(self, record: Record, *, physical: bool = True) -> Record:
        self._seq += 1
        if self._start is None:
            self._start = self._previous = record.mono_ns
        record = replace(
            record, elapsed=record.mono_ns - self._start, delta=record.mono_ns - self._previous
        )
        self._previous = record.mono_ns
        for sink in self._sinks.values():
            sink.offer(record)
        if physical:
            for receive in self._observers:
                receive(record)
        self._ring.append(record)
        self._bytes += record.memory_cost
        self._trim()
        return record

    @property
    def revision(self) -> int:
        with self._lock:
            return self._revision

    def _enrich_locked(self, record: Record) -> Record:
        stored = self._decoded.get(record.seq)
        if stored is None:
            return record
        entries = tuple(stored.entries)
        primary = next(
            (e for e in entries if e.tx_id is not None and not e.unsolicited), entries[0]
        )
        command_id = (
            primary.command_id
            or next((e.command_id for e in entries if e.command_id), None)
            or record.command_id
        )
        decoded = (
            primary.decoded
            if primary.tx_id is not None
            else tuple(item for entry in entries for item in entry.decoded)
        )
        return replace(
            record,
            command_id=command_id,
            unsolicited=primary.unsolicited,
            decoded=decoded,
            problem=primary.problem,
            frames=entries,
        )

    def enrich(self, record: Record) -> Record:
        """Return an immutable copy with decoded metadata attached (never mutates ring)."""
        if record.session != self.session:
            return record
        with self._lock:
            return self._enrich_locked(record)

    def enrichments(self, record: Record) -> tuple[FrameDecode, ...]:
        """All per-frame decoded entries paired to this physical Rx record."""
        if record.session != self.session:
            return ()
        with self._lock:
            stored = self._decoded.get(record.seq)
            return tuple(stored.entries) if stored else ()

    def _pending_rx(self, event: Frame) -> Record | None:
        """Pair only by exact chunk identity, or exact legacy raw/tx match consumed once."""
        if not self._ring:
            return None
        if event.chunk_id:
            row = self._chunk_seqs.get(event.chunk_id)
            if row is not None and (not event.peer or row.peer == event.peer):
                return row
            return None
        return self._take_legacy((event.data, event.matched_tx_id, event.peer))

    def _post_frame(self, event: Frame) -> None:
        received = event.received
        assert received is not None
        if not (
            received.decoded_response
            or received.values
            or received.command_id
            or received.unsolicited
        ):
            return
        target = self._pending_rx(event)
        if target is not None:
            entry = FrameDecode(
                received.command_id or target.command_id,
                event.matched_tx_id is None or received.unsolicited,
                received.values,
                received.problem.code if received.problem is not None else "",
                event.matched_tx_id,
            )
            # Reinsert even for a second frame in the same chunk. Each live row appears
            # once, in order of its latest decode, regardless of the number of readers.
            self._revision += 1
            row = self._decoded.pop(target.seq, None)
            if row is None:
                row = _DecodedRow(target, self._revision, [])
            else:
                row.revision = self._revision
            row.entries.append(entry)
            self._decoded[target.seq] = row
            entry_cost = _frame_decode_cost(entry)
            prev_cost = self._decoded_cost.get(target.seq)
            delta = entry_cost if prev_cost is not None else entry_cost + _SIDE_TABLE_ROW_COST
            self._decoded_cost[target.seq] = delta if prev_cost is None else prev_cost + delta
            self._bytes += delta
            if self._observers:
                updated = self._enrich_locked(target)
                for receive in self._observers:
                    receive(updated)
            self._trim()
            return
        now = time.monotonic_ns()
        base = (
            self.session,
            self._seq + 1,
            event.t_ns,
            time.time_ns() - (now - event.t_ns),
            self.channel,
        )
        self._append(
            Record(
                *base,
                "rx",
                event.data,
                event.peer,
                "",
                event.matched_tx_id,
                command_id=received.command_id,
                unsolicited=event.matched_tx_id is None or received.unsolicited,
                decoded=received.values,
                problem=received.problem.code if received.problem is not None else "",
                error=received.problem is not None,
            ),
            physical=False,
        )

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
        while self._ring and (
            len(self._ring) > self._limit or self._bytes + self._chunk_bytes > self._budget
        ):
            evicted = self._ring.popleft()
            self._bytes -= evicted.memory_cost
            self._bytes -= self._decoded_cost.pop(evicted.seq, 0)
            self._decoded.pop(evicted.seq, None)
            if evicted.direction == "rx":
                if next(iter(self._chunk_seqs.values()), None) is evicted:
                    chunk_id, _ = self._chunk_seqs.popitem(last=False)
                    self._chunk_bytes -= _chunk_cost(chunk_id)
                key = (evicted.raw, evicted.tx_ref, evicted.peer)
                self._take_legacy(key, evicted=evicted)
            self._lost += 1

    def resize(self, limit: int) -> None:
        with self._lock:
            self._limit = max(1, limit)
            self._trim()

    def _updates_locked(self, after: int, revision: int) -> tuple[Record, ...]:
        updates: list[Record] = []
        for row in reversed(self._decoded.values()):
            if row.revision <= revision:
                break
            if row.record.seq <= after:
                updates.append(self._enrich_locked(row.record))
        return tuple(updates)

    def since(self, after: int, *, revision: int | None = None) -> Batch:
        """Snapshot new rows and, optionally, later decodes of already delivered rows.

        Pass the previous batch's last and revision together. Both cursors advance
        under the same lock, so a concurrent decode always reaches this or the next batch.
        """
        with self._lock:
            rows: list[Record] = []
            for r in reversed(self._ring):
                if r.seq <= after:
                    break
                rows.append(r)
            first = self._seq - len(self._ring) + 1
            updates: tuple[Record, ...] = ()
            if revision is not None and revision != self._revision and after >= first:
                updates = self._updates_locked(after, revision)
            return Batch(
                tuple(self._enrich_locked(r) for r in reversed(rows)),
                first,
                self._seq,
                self._lost,
                self._revision,
                updates,
            )

    def clear(self) -> None:
        with self._lock:
            self._ring.clear()
            self._clear_pending()
            self._decoded.clear()
            self._decoded_cost.clear()
            self._revision += 1
            self._lost = self._bytes = 0

    def reset_stats(self) -> None:
        with self._lock:
            self.stats = Totals()
