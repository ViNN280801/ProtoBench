"""Qt signal/timer adapter for the Qt-free session delivery queue."""

from __future__ import annotations

import math

from PySide6.QtCore import QObject, QTimer, Signal

from protobench.application.transport.delivery import BULK_PERIOD_NS, DeliveryLane
from protobench.application.transport.ports import Clock
from protobench.application.transport.session import ChannelSession, EventKind
from protobench.domain.transport import ChannelState


class QtSessionPump(QObject):
    """Move queued session events to the GUI thread without any backend I/O."""

    work_ready = Signal(object)

    def __init__(
        self, session: ChannelSession, clock: Clock, parent: QObject | None = None
    ) -> None:
        super().__init__(parent)
        self._session = session
        self._clock = clock
        self._last_bulk_ns: int | None = None
        self._bulk_timer = QTimer(self)
        self._bulk_timer.setSingleShot(True)
        self._bulk_timer.timeout.connect(self._on_bulk_timer)
        self._close_timer = QTimer(self)
        self._close_timer.setInterval(50)
        self._close_timer.timeout.connect(self._on_close_timer)
        self._session.delivery.set_notifier(self.work_ready.emit)
        self.work_ready.connect(self._on_work)
        self._unsubscribe_state = self._session.subscribe(
            frozenset({EventKind.STATE}), lambda _event: self._sync_close_timer()
        )

    def drain_now(self) -> None:
        """Drain both lanes on the calling GUI thread (also used by deterministic Qt tests)."""
        self._session.drain_control()
        now_ns = self._clock.monotonic_ns()
        if self._session.drain_bulk(now_ns, force=True):
            self._last_bulk_ns = now_ns
        self._session.check_close_timeout()

    def shutdown(self) -> None:
        self._unsubscribe_state()
        self._session.close()
        self.drain_now()
        self._bulk_timer.stop()
        self._close_timer.stop()
        self._session.delivery.set_notifier(lambda _lane: None)

    def _on_work(self, lane: object) -> None:
        self._session.drain_control()
        now_ns = self._clock.monotonic_ns()
        if self._session.state in (ChannelState.CLOSED, ChannelState.STUCK):
            if self._session.drain_bulk(now_ns, force=True):
                self._last_bulk_ns = now_ns
        elif self._session.drain_bulk(now_ns):
            self._last_bulk_ns = now_ns
            self._bulk_timer.stop()
        elif lane is DeliveryLane.BULK and not self._session.delivery.empty:
            self._schedule_bulk(now_ns)
        self._sync_close_timer()

    def _schedule_bulk(self, now_ns: int) -> None:
        if self._last_bulk_ns is None or self._bulk_timer.isActive():
            return
        remaining_ns = BULK_PERIOD_NS - (now_ns - self._last_bulk_ns)
        if remaining_ns > 0:
            self._bulk_timer.start(math.ceil(remaining_ns / 1_000_000))

    def _on_bulk_timer(self) -> None:
        now_ns = self._clock.monotonic_ns()
        # A coarse timer may fire early, or a control wake may have drained since
        # scheduling. Keep the same deadline check as the normal delivery path.
        if self._session.drain_bulk(now_ns):
            self._last_bulk_ns = now_ns
        elif not self._session.delivery.empty:
            self._schedule_bulk(now_ns)

    def _on_close_timer(self) -> None:
        self._session.check_close_timeout()
        self._sync_close_timer()

    def _sync_close_timer(self) -> None:
        if self._session.state is ChannelState.CLOSING and not self._close_timer.isActive():
            self._close_timer.start()
        elif self._session.state is not ChannelState.CLOSING:
            self._close_timer.stop()
