"""A bounded live history and cancellable background filtering of immutable records."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from threading import Event, Thread

from protobench.application.exchange import MIB, Record
from protobench.application.observation import LiveFeed, Source, Trace
from protobench.application.observation_filters import Filters, Predicate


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
        self._ring: deque[Record] = deque()
        self._matches: deque[Record] = deque()
        self._request: tuple[int, Predicate, bool] = (0, Filters().compile(), False)
        self._stop = Event()
        self._wake = Event()
        self.page = Page(
            trace.source, (), 0, trace.lost, -1, None, trace.incomplete, trace.filtered
        )
        Thread(target=self._run, name="observation-filter", daemon=True).start()

    def search(self, filters: Filters) -> int:
        revision = self._request[0] + 1
        self._request = revision, filters.compile(), filters != Filters()
        self._wake.set()
        return revision

    def close(self) -> None:
        if self.feed is not None:
            self.feed.close()
        self._stop.set()
        self._wake.set()

    def _append(self, rows: tuple[Record, ...], match: Predicate, incremental: bool) -> None:
        for row in rows:
            self._ring.append(row)
            self._cost += row.memory_cost
            if incremental and match(self._trace.source, row):
                self._matches.append(row)
            while self._ring and (self._cost > self._budget or len(self._ring) > self._capacity):
                first = self._ring.popleft()
                self._cost -= first.memory_cost
                self._evicted += 1
                if self._matches and self._matches[0] is first:
                    self._matches.popleft()

    def _repair(self, updates: dict[int, Record]) -> None:
        # An annotation that arrived after publication can change filter membership.
        self._ring = deque(updates.get(row.seq, row) for row in self._ring)
        self._cost = sum(row.memory_cost for row in self._ring)
        while self._ring and self._cost > self._budget:
            self._cost -= self._ring.popleft().memory_cost
            self._evicted += 1

    def _update(self) -> None:
        trace, feed = self._trace, self.feed
        revision, match, filtered = self._request
        rebuild = self.page.revision != revision
        if feed is not None:
            rows, updates = feed.take()
            if updates:
                self._repair(updates)
                self._matches.clear()
                rebuild = True
            if not rows and not rebuild and feed.lost + self._evicted == self.page.lost:
                return
            self._append(rows, match, not rebuild)
            received = len(self._ring) + self._evicted + feed.lost
            lost = self._evicted + feed.lost
        else:
            received, lost = len(trace.records), trace.lost
        history = trace.records if feed is None else self._ring
        if rebuild:
            selected: deque[Record] = deque()
            for row in history:
                if self._stop.is_set() or revision != self._request[0]:
                    return
                if match(trace.source, row):
                    selected.append(row)
            self._matches = selected
        if self._request[0] == revision:
            self.page = Page(
                trace.source,
                tuple(self._matches),
                received,
                lost,
                revision,
                history[-1].wall_ns if history else None,
                trace.incomplete
                or bool(lost)
                or bool(trace.source.coverage)
                or bool(feed and feed.incomplete),
                filtered or trace.filtered,
            )

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            self._update()
            if not self._stop.is_set():
                self._wake.wait(0.016 if self.feed is not None else None)
