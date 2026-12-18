"""The process-wide monotonic clock used by every channel."""

from __future__ import annotations

import time


class PerfCounterClock:
    """Nanoseconds from ``time.perf_counter_ns`` behind the application Clock port."""

    def monotonic_ns(self) -> int:
        return time.perf_counter_ns()
