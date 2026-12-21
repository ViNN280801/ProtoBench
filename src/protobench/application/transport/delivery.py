"""A lossless per-session deque with immediate control and 30 Hz bulk delivery."""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable
from enum import StrEnum
from typing import TypeAlias

from protobench.domain.devices import ChannelKind
from protobench.domain.transport import BulkEvent, ControlEvent, SessionEvent

BULK_PERIOD_NS = 33_333_333


class DeliveryLane(StrEnum):
    CONTROL = "control"
    BULK = "bulk"


Event: TypeAlias = SessionEvent


class SessionDelivery:
    """Thread-safe producer side and GUI-side draining for one session.

    Deques are deliberately unbounded: display rings may evict, transport frames and recorded
    values may not. Control posts wake for every event. Bulk posts wake only on an empty to
    nonempty edge; a post arriving after a drain sees a new edge and cannot lose its wake.
    """

    def __init__(self, notify: Callable[[DeliveryLane], None]) -> None:
        self._notify = notify
        # Composition supplies the actual settings before the worker starts.
        self.configure: Callable[[ChannelKind, bool], None] = lambda _kind, _tls: None
        self.observer: Callable[[Event], None] | None = None
        self._lock = threading.Lock()
        self._control: deque[ControlEvent] = deque()
        self._bulk: deque[BulkEvent] = deque()
        self._last_bulk_ns: int | None = None

    def set_notifier(self, notify: Callable[[DeliveryLane], None]) -> None:
        """Install the GUI wake callback before the worker starts."""
        with self._lock:
            self._notify = notify

    def put(self, event: Event) -> None:
        with self._lock:
            if self.observer is not None:
                self.observer(event)
            if isinstance(event, ControlEvent):
                lane = DeliveryLane.CONTROL
                self._control.append(event)
                wake = True
            else:
                lane = DeliveryLane.BULK
                wake = not self._bulk
                self._bulk.append(event)
        if wake:
            self._notify(lane)

    def drain_control(self) -> tuple[ControlEvent, ...]:
        with self._lock:
            events = tuple(self._control)
            self._control.clear()
        return events

    def drain_bulk(self, now_ns: int, *, force: bool = False) -> tuple[BulkEvent, ...]:
        with self._lock:
            due = (
                force or self._last_bulk_ns is None or now_ns - self._last_bulk_ns >= BULK_PERIOD_NS
            )
            if not due or not self._bulk:
                return ()
            events = tuple(self._bulk)
            self._bulk.clear()
            self._last_bulk_ns = now_ns
        return events

    @property
    def empty(self) -> bool:
        with self._lock:
            return not self._control and not self._bulk
