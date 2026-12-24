"""``Timer`` port over single-shot ``QTimer`` timers on the GUI thread (AD 7.4)."""

from __future__ import annotations

import shiboken6
import threading
import weakref
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QCoreApplication, QObject, Qt, QThread, QTimer, Signal

from protobench.application.ports import Clock, TimerHandle
from protobench.application.programs import PerfCounterClock

MS_NS = 1_000_000


def _delay_ms(t_ns: int, now_ns: int) -> int:
    if t_ns <= now_ns:
        return 0
    return max(1, (t_ns - now_ns + MS_NS - 1) // MS_NS)


def _stop_timer(timer: Any) -> None:
    try:
        timer.stop()
        timer.deleteLater()
    except RuntimeError:
        pass


class _QtTimerHandle:
    def __init__(self, owner_ref: weakref.ref[QtTimer]) -> None:
        self._owner_ref = owner_ref
        self._timer: Any = None
        self._done = False
        self._lock = threading.Lock()

    def bind(self, timer: QTimer) -> bool:
        with self._lock:
            if self._done:
                return False
            self._timer = timer
            return True

    def finish(self) -> None:
        with self._lock:
            self._done = True
            self._timer = None

    def cancel(self) -> None:
        with self._lock:
            self._done = True
            timer, self._timer = self._timer, None
        owner = self._owner_ref()
        if timer is not None and owner is not None:
            owner.cancel_timer(timer)
        elif timer is not None:
            _stop_timer(timer)

    @property
    def done(self) -> bool:
        with self._lock:
            return self._done


class QtTimer(QObject):
    """Schedules ``call_at`` callbacks on the owner thread via single-shot ``QTimer``.

    Timers have no widget parent: a closed or C++-destroyed ``ProgramsArea`` can never be
    touched by late timer creation. ``call_at`` and ``cancel`` are safe cross-thread.
    """

    _schedule_requested = Signal(object, object)
    _cancel_requested = Signal(object)

    def __init__(self, parent: QObject | None = None, clock: Clock | None = None) -> None:
        super().__init__(QCoreApplication.instance())
        self._parent = parent
        self._clock = clock or PerfCounterClock()
        self._active: set[_QtTimerHandle] = set()
        self._state_lock = threading.Lock()
        self._closed = False
        self._schedule_requested.connect(self._schedule_slot, Qt.ConnectionType.QueuedConnection)
        self._cancel_requested.connect(self._cancel_slot, Qt.ConnectionType.QueuedConnection)

    def _is_closed(self) -> bool:
        with self._state_lock:
            return self._closed or not shiboken6.isValid(self)

    def call_at(self, t_ns: int, cb: Callable[[], None]) -> TimerHandle:
        handle = _QtTimerHandle(weakref.ref(self))
        with self._state_lock:
            if self._closed or not shiboken6.isValid(self):
                handle.cancel()
                return handle
            self._active.add(handle)
        try:
            if QThread.currentThread() is self.thread():
                self._schedule_slot(t_ns, (handle, cb))
            else:
                self._schedule_requested.emit(t_ns, (handle, cb))
        except RuntimeError:
            handle.cancel()
            self._discard(handle)
        return handle

    def _schedule_slot(self, t_ns: int, payload: tuple[_QtTimerHandle, Callable[[], None]]) -> None:
        handle, cb = payload
        if self._is_closed() or handle.done:
            self._discard(handle)
            return
        try:
            timer = QTimer(None)
            timer.setSingleShot(True)
            timer.setTimerType(Qt.TimerType.PreciseTimer)
        except RuntimeError:
            handle.cancel()
            self._discard(handle)
            return
        if not handle.bind(timer):
            _stop_timer(timer)
            self._discard(handle)
            return

        def fire() -> None:
            if handle.done or self._is_closed():
                handle.finish()
                self._discard(handle)
                _stop_timer(timer)
                return
            now_ns = self._clock.monotonic_ns()
            if t_ns > now_ns:
                timer.start(_delay_ms(t_ns, now_ns))
                return
            handle.finish()
            self._discard(handle)
            try:
                timer.deleteLater()
            except RuntimeError:
                pass
            cb()

        timer.timeout.connect(fire)
        timer.start(_delay_ms(t_ns, self._clock.monotonic_ns()))

    def cancel_timer(self, timer: Any) -> None:
        try:
            thread_fn = getattr(timer, "thread", None)
            thread = thread_fn() if callable(thread_fn) else None
            if thread is None or QThread.currentThread() is thread:
                self._cancel_slot(timer)
            else:
                self._cancel_requested.emit(timer)
        except RuntimeError:
            pass

    def _cancel_slot(self, timer: Any) -> None:
        _stop_timer(timer)

    def _discard(self, handle: _QtTimerHandle) -> None:
        with self._state_lock:
            self._active.discard(handle)

    def close(self) -> None:
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            handles = list(self._active)
            self._active.clear()
        for handle in handles:
            handle.cancel()
