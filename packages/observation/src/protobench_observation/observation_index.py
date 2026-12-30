"""A bounded live history and cancellable background filtering of immutable records."""

from __future__ import annotations

from dataclasses import dataclass
from threading import Event, Thread

from protobench_observation.exchange import MIB, Record
from protobench_observation.observation import LiveFeed, Source, Trace
from protobench_observation.observation_filters import Filters, Predicate


@dataclass(frozen=True, slots=True)
class Page:
    source: Source
    rows: tuple[Record, ...]
    received: int
    lost: int
    revision: int
    last_ns: int | None
    incomplete: bool
    filtered: bool

    def export(self) -> Trace:
        return Trace(self.source, self.rows, self.incomplete, True, self.lost)


class ObservationIndex:
    """Publish a complete result only if it still matches the latest filter."""

    def __init__(
        self,
        trace: Trace,
        feed: LiveFeed | None = None,
        *,
        capacity: int = 200_000,
        budget: int = 64 * MIB,
    ) -> None:
        self._trace = trace
        self.feed = feed
        self._capacity = capacity
        self._budget = budget
        self._cost = self._evicted = 0
        # Arrival positions preserve display order across gaps and out-of-order decodes.
        self._ring: dict[int, Record] = {}
        self._rx_positions: dict[int, int] = {}
        self._matches: dict[int, Record] = {}
        self._request: tuple[int, Predicate | None] = (0, None)
        self._stop = Event()
        self._wake = Event()
        self.page = Page(
            trace.source, (), 0, trace.lost, -1, None, trace.incomplete, trace.filtered
        )
        Thread(target=self._run, name="observation-filter", daemon=True).start()

    def search(self, filters: Filters) -> int:
        revision = self._request[0] + 1
        self._request = revision, filters.compile() if filters != Filters() else None
        self._wake.set()
        return revision

    def close(self) -> None:
        if self.feed is not None:
            self.feed.close()
        self._stop.set()
        self._wake.set()

    def _trim(self) -> None:
        while self._ring and (self._cost > self._budget or len(self._ring) > self._capacity):
            # Positions are consecutive, independent of the source's sequence numbers.
            position = self._evicted
            first = self._ring.pop(position)
            self._cost -= first.memory_cost
            self._evicted += 1
            self._matches.pop(position, None)
            if self._rx_positions.get(first.seq) == position:
                del self._rx_positions[first.seq]

    def _append(self, rows: tuple[Record, ...], match: Predicate | None) -> None:
        for row in rows:
            position = self._evicted + len(self._ring)
            self._ring[position] = row
            self._cost += row.memory_cost
            if row.direction == "rx":
                self._rx_positions[row.seq] = position
            if match is not None and match(self._trace.source, row):
                self._matches[position] = row
            self._trim()

    def _repair(self, updates: dict[int, Record], match: Predicate | None) -> None:
        inserted = False
        for seq, row in updates.items():
            position = self._rx_positions.get(seq)
            if position is None:
                continue
            previous = self._ring[position]
            self._cost += row.memory_cost - previous.memory_cost
            self._ring[position] = row
            if match is not None:
                if match(self._trace.source, row):
                    inserted |= position not in self._matches
                    self._matches[position] = row
                else:
                    self._matches.pop(position, None)
        self._trim()
        # Replacements preserve dict order. Only new matches can precede existing ones.
        if inserted:
            self._matches = {p: self._matches[p] for p in sorted(self._matches)}

    def _consume(self, feed: LiveFeed, match: Predicate | None, rebuild: bool) -> bool:
        rows, updates = feed.take()
        if not (rows or updates or rebuild):
            return feed.lost + self._evicted != self.page.lost or (
                feed.incomplete and not self.page.incomplete
            )
        incremental = None if rebuild else match
        if updates:
            self._repair(updates, incremental)
        self._append(rows, incremental)
        return True

    def _offline_rows(self, revision: int, match: Predicate | None) -> tuple[Record, ...] | None:
        if match is None:
            return self._trace.records
        selected: list[Record] = []
        for row in self._trace.records:
            if self._stop.is_set() or revision != self._request[0]:
                return None
            if match(self._trace.source, row):
                selected.append(row)
        return tuple(selected)

    def _live_rows(self, revision: int, match: Predicate | None) -> tuple[Record, ...] | None:
        if self.page.revision != revision:
            self._matches.clear()
            if match is not None:
                for position, row in self._ring.items():
                    if self._stop.is_set() or revision != self._request[0]:
                        return None
                    if match(self._trace.source, row):
                        self._matches[position] = row
        return tuple((self._matches if match is not None else self._ring).values())

    def _update(self) -> None:
        trace, feed = self._trace, self.feed
        revision, match = self._request
        if feed is not None:
            if not self._consume(feed, match, self.page.revision != revision):
                return
            lost = self._evicted + feed.lost
            received = len(self._ring) + lost
            last = self._ring[next(reversed(self._ring))] if self._ring else None
            rows = self._live_rows(revision, match)
        else:
            received, lost = len(trace.records), trace.lost
            last = trace.records[-1] if trace.records else None
            rows = self._offline_rows(revision, match)
        if rows is not None and self._request[0] == revision:
            self.page = Page(
                trace.source,
                rows,
                received,
                lost,
                revision,
                last.wall_ns if last else None,
                trace.incomplete
                or bool(lost)
                or bool(trace.source.coverage)
                or bool(feed and feed.incomplete),
                match is not None or trace.filtered,
            )

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            self._update()
            if not self._stop.is_set():
                self._wake.wait(0.016 if self.feed is not None else None)
