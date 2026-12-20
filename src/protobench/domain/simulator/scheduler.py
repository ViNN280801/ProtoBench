"""A single, explicitly advanced clock for all virtual sessions."""

from __future__ import annotations

import heapq
from collections.abc import Callable

MAX_EVENTS = 16_384


def natural(value: int, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError("invalid integer or out of range")
    return value


class Scheduler:
    """FIFO for equal timestamps, including events added during dispatch.

    A callback can schedule another event or perform immediate I/O. It cannot
    advance the clock. Bound both queued work and same-time rescheduling.
    """

    def __init__(self) -> None:
        self._now = 0
        self._serial = 0
        self._events: list[tuple[int, int, Callable[[], None]]] = []
        self._dispatching = False

    def monotonic_ns(self) -> int:
        return self._now

    def at(self, when_ns: int, callback: Callable[[], None]) -> None:
        natural(when_ns, self._now)
        if len(self._events) >= MAX_EVENTS:
            raise BufferError("simulator schedule full")
        self._serial += 1
        heapq.heappush(self._events, (when_ns, self._serial, callback))

    def next_time(self, deadline_ns: int) -> int:
        return min(deadline_ns, self._events[0][0]) if self._events else deadline_ns

    def advance_to(self, when_ns: int) -> None:
        self.dispatch_until(when_ns, MAX_EVENTS)

    def dispatch_until(self, when_ns: int, budget: int) -> int:
        """Advance time and return the event budget left for the enclosing wait."""
        natural(when_ns, self._now)
        natural(budget)
        if self._dispatching:
            raise RuntimeError("nested virtual wait")
        self._dispatching = True
        try:
            while self._events and self._events[0][0] <= when_ns:
                if not budget:
                    raise RuntimeError("event budget exhausted")
                budget -= 1
                self._now, _, callback = heapq.heappop(self._events)
                callback()
            self._now = when_ns
            return budget
        finally:
            self._dispatching = False
