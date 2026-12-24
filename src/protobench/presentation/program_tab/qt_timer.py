"""``Timer`` port over single-shot ``QTimer`` timers on the GUI thread (AD 7.4)."""

from __future__ import annotations

import shiboken6
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, QTimer

from protobench.application.ports import Clock, TimerHandle
from protobench.application.programs import PerfCounterClock


class _QtTimerHandle:
    def __init__(self, timer: QTimer) -> None:
        self._timer: QTimer | None = timer
        self._done = False

    def cancel(self) -> None:
        self._done = True
        timer, self._timer = self._timer, None
        if timer is not None and shiboken6.isValid(timer):
            timer.stop()
            timer.deleteLater()

    def finish(self) -> None:
        timer, self._timer = self._timer, None
        self._done = True
        if timer is not None and shiboken6.isValid(timer):
            timer.deleteLater()

    @property
    def done(self) -> bool:
        return self._done


class QtTimer:
    """Schedules ``call_at`` callbacks on the GUI thread via single-shot ``QTimer``."""

    def __init__(self, parent: QObject | None = None, clock: Clock | None = None) -> None:
        self._parent = parent
        self._clock = clock or PerfCounterClock()
        self._active: set[_QtTimerHandle] = set()

    def call_at(self, t_ns: int, cb: Callable[[], None]) -> TimerHandle:
        delay_ms = max(0, (t_ns - self._clock.monotonic_ns()) // 1_000_000)
        timer = QTimer(self._parent)
        timer.setSingleShot(True)
        timer.setTimerType(Qt.TimerType.PreciseTimer)
        handle = _QtTimerHandle(timer)
        self._active.add(handle)

        def fire() -> None:
            if handle.done:
                return
            self._active.discard(handle)
            handle.finish()
            cb()

        timer.timeout.connect(fire)
        timer.start(int(delay_ms))
        return handle

    def close(self) -> None:
        for handle in list(self._active):
            handle.cancel()
        self._active.clear()
