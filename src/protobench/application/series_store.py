"""AD 7.3 ``SeriesStore``: in-memory ``array('d')`` chunks with incremental slice cursors.

Keys are ``(source, name)`` where ``source`` is a run id for experiment series [D17]
(ES 6.1 line 575) or a session id for session series (AD 7.3 line 973). Two parallel
``array('d')`` arrays per chunk store time offsets relative to the series origin and
float values, so ``t_mono_ns`` round-trips as exact integer ns for run durations below
2**53 ns (about 104 days) at any system uptime.

Policy decisions (documented in W29 manifest):
- A47 caps memory per series without a number: default ``200_000`` points per series
  (matching AD 6.7 ring default); oldest whole chunk is dropped on overflow while every
  accepted point is handed to ``sink`` in strict per-series arrival order (no disk loss).
- ES 6.1 types: ints/bools become floats; text and non-finite values are rejected as
  samples (counted in ``invalid_dropped``). Non-decreasing ``t_mono_ns`` per series is
  enforced; out-of-order points are refused and counted in ``out_of_order_dropped``.
- Cursors are monotonic per-series sequence indices (never evicted indices), so
  incremental reads never repeat or skip a point and callers detect eviction through
  ``SeriesSlice.evicted_before``. Lock hold times cover array work only. Lock hierarchy is
strictly ``_sink_lock`` -> ``_lock``: ``_sink_lock`` serializes per-series ordering of
memory append and external ``sink.append`` delivery, ``_sink.append`` runs WITHOUT
``_lock`` held (slow sinks never block plot readers and reentrant ``count``/``slice``/
``slices`` calls from the sink never deadlock), and ``_lock`` is never held while taking
``_sink_lock``. Sinks must call only read methods, not reenter ``append`` on other keys.
"""

from __future__ import annotations

from array import array
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from threading import Lock, RLock
from typing import Protocol

from protobench.domain.program.journal import (
    DEFAULT_MAX_POINTS_PER_SERIES,
    SERIES_CHUNK_SIZE,
    SeriesKey,
    to_series_float,
)


class SampleSink(Protocol):
    """Sink handed each accepted point in arrival order without store lock held (AD 7.4)."""

    def append(self, key: SeriesKey, t_ns: int, value: float) -> None: ...


@dataclass(frozen=True, slots=True)
class SeriesSlice:
    key: SeriesKey
    points: tuple[tuple[int, float], ...]
    next_cursor: int
    evicted_before: bool
    first_available_cursor: int
    end_cursor: int


@dataclass(frozen=True, slots=True)
class SeriesStoreStats:
    series_count: int
    retained_points: int
    evicted_points: int
    out_of_order_dropped: int
    invalid_dropped: int
    sink_errors: int
    max_points_per_series: int


class _Chunk:
    __slots__ = ("ts", "vs")

    def __init__(self) -> None:
        self.ts = array("d")
        self.vs = array("d")

    def __len__(self) -> int:
        return len(self.ts)

    def extend_range(
        self, start: int, stop: int, origin_ns: int, out: list[tuple[int, float]]
    ) -> None:
        ts_slice = self.ts[start:stop]
        vs_slice = self.vs[start:stop]
        for t_off, val in zip(ts_slice, vs_slice, strict=True):
            out.append((origin_ns + int(t_off), val))


class _SeriesBuffer:
    __slots__ = (
        "chunks",
        "chunk_cap",
        "count",
        "end_cursor",
        "first_cursor",
        "last_t_ns",
        "max_points",
        "origin_ns",
    )

    def __init__(self, origin_ns: int, chunk_cap: int, max_points: int) -> None:
        self.chunks: deque[_Chunk] = deque()
        self.origin_ns = origin_ns
        self.chunk_cap = chunk_cap
        self.max_points = max_points
        self.count = 0
        self.end_cursor = 0
        self.first_cursor = 0
        self.last_t_ns = origin_ns

    def add(self, t_ns: int, value: float) -> int:
        if not self.chunks or len(self.chunks[-1]) >= self.chunk_cap:
            self.chunks.append(_Chunk())
        chunk = self.chunks[-1]
        chunk.ts.append(float(t_ns - self.origin_ns))
        chunk.vs.append(value)
        self.count += 1
        self.end_cursor += 1
        self.last_t_ns = t_ns
        evicted_now = 0
        while self.count > self.max_points and len(self.chunks) > 1:
            old = self.chunks.popleft()
            removed = len(old)
            self.count -= removed
            self.first_cursor += removed
            evicted_now += removed
        return evicted_now

    def slice(
        self, cursor: int, limit: int | None
    ) -> tuple[tuple[tuple[int, float], ...], int, bool, int]:
        """Return ``(points, next_cursor, evicted_before, first_available_cursor)``.

        Identity: ``next_cursor == min(end_cursor, max(cursor, first_available_cursor)
        + len(points))``; when ``cursor`` is past the stream end the cursor is reset to
        ``end_cursor`` with an empty slice.
        """
        evicted_before = cursor < self.first_cursor
        start = max(cursor, self.first_cursor)
        end = self.end_cursor
        step = max(0, limit) if limit is not None else max(0, end - start)
        stop = min(end, start + step)
        if start >= stop:
            return (), min(end, start), evicted_before, self.first_cursor
        out: list[tuple[int, float]] = []
        chunk_start = self.first_cursor
        for chunk in self.chunks:
            chunk_end = chunk_start + len(chunk)
            lo = max(start, chunk_start)
            hi = min(stop, chunk_end)
            if lo < hi:
                chunk.extend_range(lo - chunk_start, hi - chunk_start, self.origin_ns, out)
            chunk_start = chunk_end
        return tuple(out), stop, evicted_before, self.first_cursor


def _valid_key(key: SeriesKey) -> bool:
    return len(key) == 2 and bool(key[0]) and bool(key[1])


class SeriesStore:
    """Thread-safe AD 7.3 store with bounded chunks and incremental slice cursors."""

    def __init__(
        self,
        *,
        max_points_per_series: int = DEFAULT_MAX_POINTS_PER_SERIES,
        chunk_size: int = SERIES_CHUNK_SIZE,
        sink: SampleSink | None = None,
    ) -> None:
        if max_points_per_series < 1:
            raise ValueError("max_points_per_series must be >= 1")
        if chunk_size < 1:
            raise ValueError("chunk_size must be >= 1")
        self._max_points = max_points_per_series
        self._chunk_cap = min(chunk_size, max_points_per_series)
        self._sink = sink
        self._lock = Lock()
        self._sink_lock = RLock()
        self._buffers: dict[SeriesKey, _SeriesBuffer] = {}
        self._evicted_points = 0
        self._out_of_order_dropped = 0
        self._invalid_dropped = 0
        self._sink_errors = 0

    def append(self, key: SeriesKey, t_ns: int, value: float) -> bool:
        """Append one point; returns False when rejected (non-numeric, NaN, out-of-order)."""
        v = to_series_float(value) if _valid_key(key) else None
        if v is None:
            with self._lock:
                self._invalid_dropped += 1
            return False
        with self._sink_lock:
            with self._lock:
                buf = self._buffers.get(key)
                if buf is not None and t_ns < buf.last_t_ns:
                    self._out_of_order_dropped += 1
                    return False
                if buf is None:
                    buf = _SeriesBuffer(t_ns, self._chunk_cap, self._max_points)
                    self._buffers[key] = buf
                self._evicted_points += buf.add(t_ns, v)
            if self._sink is not None:
                try:
                    self._sink.append(key, t_ns, v)
                except Exception:
                    with self._lock:
                        self._sink_errors += 1
            return True

    def _slice_locked(self, key: SeriesKey, cursor: int, limit: int | None) -> SeriesSlice:
        buf = self._buffers.get(key)
        if buf is None:
            return SeriesSlice(key, (), 0, False, 0, 0)
        points, next_cursor, evicted_before, first_avail = buf.slice(cursor, limit)
        return SeriesSlice(key, points, next_cursor, evicted_before, first_avail, buf.end_cursor)

    def slice(self, key: SeriesKey, cursor: int = 0, *, limit: int | None = None) -> SeriesSlice:
        with self._lock:
            return self._slice_locked(key, cursor, limit)

    def slices(
        self,
        keys: Iterable[SeriesKey],
        cursors: Mapping[SeriesKey, int] | None = None,
        *,
        limit: int | None = None,
    ) -> dict[SeriesKey, SeriesSlice]:
        """Batch slice for one plot across several sessions/run ids (AD 7.3, A(T))."""
        out: dict[SeriesKey, SeriesSlice] = {}
        with self._lock:
            for key in keys:
                cur = 0 if cursors is None else cursors.get(key, 0)
                out[key] = self._slice_locked(key, cur, limit)
        return out

    def cursor(self, key: SeriesKey) -> int:
        with self._lock:
            buf = self._buffers.get(key)
            return 0 if buf is None else buf.end_cursor

    def count(self, key: SeriesKey) -> int:
        with self._lock:
            buf = self._buffers.get(key)
            return 0 if buf is None else buf.count

    def series_keys(self) -> tuple[SeriesKey, ...]:
        with self._lock:
            return tuple(sorted(self._buffers))

    @property
    def stats(self) -> SeriesStoreStats:
        with self._lock:
            return SeriesStoreStats(
                series_count=len(self._buffers),
                retained_points=sum(b.count for b in self._buffers.values()),
                evicted_points=self._evicted_points,
                out_of_order_dropped=self._out_of_order_dropped,
                invalid_dropped=self._invalid_dropped,
                sink_errors=self._sink_errors,
                max_points_per_series=self._max_points,
            )
