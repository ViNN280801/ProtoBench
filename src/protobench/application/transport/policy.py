"""Application-wide timing policies, scoped so embedders keep their own choices."""

from __future__ import annotations

import sys
import threading
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass

SWITCH_INTERVAL_S = 0.001


@dataclass(frozen=True, slots=True)
class _Lease:
    number: int


class SwitchIntervalPolicy:
    """Reference-counted 1 ms GIL switching with conservative restoration.

    The previous value is restored only when the policy changed it and the current value is
    still the value installed by the policy. A finer interval belonging to the host is kept.
    """

    def __init__(self, interval_s: float = SWITCH_INTERVAL_S) -> None:
        if not 0 < interval_s <= SWITCH_INTERVAL_S:
            raise ValueError("switch interval must be in (0, 0.001]")
        self._interval_s = interval_s
        self._lock = threading.Lock()
        self._leases = 0
        self._next_lease = 0
        self._previous: float | None = None

    @contextmanager
    def scoped(self) -> Generator[None, None, None]:
        """Apply the policy for one application run; safe to nest and to leave by exception."""
        lease = self._acquire()
        try:
            yield
        finally:
            self._release(lease)

    def _acquire(self) -> _Lease:
        with self._lock:
            self._next_lease += 1
            lease = _Lease(self._next_lease)
            if self._leases == 0:
                current = sys.getswitchinterval()
                if current > self._interval_s:
                    self._previous = current
                    sys.setswitchinterval(self._interval_s)
            self._leases += 1
            return lease

    def _release(self, lease: _Lease) -> None:
        del lease
        with self._lock:
            if self._leases <= 0:
                raise RuntimeError("switch interval scope released twice")
            self._leases -= 1
            if self._leases:
                return
            previous, self._previous = self._previous, None
            if previous is not None and sys.getswitchinterval() == self._interval_s:
                sys.setswitchinterval(previous)
