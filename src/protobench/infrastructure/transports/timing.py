"""Process-local Windows timer requests for short scheduled waits."""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from functools import cache

_LOG = logging.getLogger(__name__)
_PERIOD_MS = 1
_END_PERIOD_FAILED = "timeEndPeriod failed"
type _PeriodCall = Callable[[int], int]


@cache
def _period_api() -> tuple[_PeriodCall, _PeriodCall] | None:
    if sys.platform != "win32":
        return None
    try:
        version = vars(sys)["getwindowsversion"]()
        # Older Windows would change the system-wide timer resolution.
        if (version.major, version.minor, version.build) < (10, 0, 19041):
            return None
        import ctypes

        dll = vars(ctypes)["WinDLL"]("winmm.dll", winmode=0x800)
        begin, end = dll.timeBeginPeriod, dll.timeEndPeriod
        for function in (begin, end):
            function.argtypes = (ctypes.c_uint,)
            function.restype = ctypes.c_uint
        return begin, end
    except (AttributeError, ImportError, KeyError, OSError, TypeError, ValueError):
        return None


@contextmanager
def scheduled_wait() -> Generator[None]:
    """Balance each successful request, including overlapping waits on other channels."""
    api = _period_api()
    acquired = False
    if api is not None:
        try:
            acquired = api[0](_PERIOD_MS) == 0
        except OSError:
            pass
    try:
        yield
    finally:
        if acquired and api is not None:
            try:
                if api[1](_PERIOD_MS) != 0:
                    _LOG.warning(_END_PERIOD_FAILED)
            except OSError:
                _LOG.warning(_END_PERIOD_FAILED, exc_info=True)
