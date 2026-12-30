"""A lossless per-session deque with immediate control and 30 Hz bulk delivery."""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable
from enum import StrEnum
from typing import TypeAlias

from protobench_core import ChannelKind
from protobench_engine.transport import (
    BulkEvent,
    ChannelError,
    ChannelState,
    ControlEvent,
    SessionEvent,
    StateChanged,
)

BULK_PERIOD_NS = 33_333_333


class DeliveryLane(StrEnum):
    CONTROL = "control"
    BULK = "bulk"


Event: TypeAlias = SessionEvent


class SessionDelivery:
    """Thread-safe producer side and owner-thread draining for one session.

    Deques are deliberately unbounded: display rings may evict, transport frames and recorded
    values may not. Control posts wake for every event. Bulk posts wake only on an empty to
    nonempty edge. A post after a drain sees a new edge and cannot lose its wake.

    Set an optional observer before opening. It runs synchronously under the queue lock,
    so it must return promptly without raising or calling back into delivery.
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
        self._worker_state = ChannelState.CLOSED
        self._pending_loss: ChannelError | None = None
        self._last_error: str | None = None

    def set_notifier(self, notify: Callable[[DeliveryLane], None]) -> None:
        """Install the owner-thread wake callback before the worker starts."""
        with self._lock:
            self._notify = notify

    def device_lost(self, reason: str) -> None:
        """Defer discovery errors until earlier worker traffic has been published."""
        with self._lock:
            if self._last_error == reason:
                return
            if self._worker_state == ChannelState.OPEN:
                self._pending_loss = ChannelError(reason)
                return
            if self._worker_state != ChannelState.CLOSING:
                return
            # The worker drained its readers but native close may still be blocked.
            self._append_control(ChannelError(reason))
        self._notify(DeliveryLane.CONTROL)

    def finish_io(self) -> None:
        """Worker barrier after the last packet, before potentially blocking cleanup."""
        with self._lock:
            self._worker_state = ChannelState.CLOSING
            loss, self._pending_loss = self._pending_loss, None
            if loss is None:
                return
            self._append_control(loss)
        self._notify(DeliveryLane.CONTROL)

    def _append_control(self, event: ControlEvent) -> None:
        if isinstance(event, StateChanged):
            self._worker_state = event.state
            self._last_error = None
        elif isinstance(event, ChannelError):
            self._last_error = event.code
            if self._pending_loss is not None and self._pending_loss.code == event.code:
                self._pending_loss = None
        if self.observer is not None:
            self.observer(event)
        self._control.append(event)

    def put(self, event: Event) -> None:
        with self._lock:
            if isinstance(event, ControlEvent):
                lane = DeliveryLane.CONTROL
                self._append_control(event)
                wake = True
            else:
                if self.observer is not None:
                    self.observer(event)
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
