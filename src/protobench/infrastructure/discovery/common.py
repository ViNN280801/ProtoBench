"""Helpers shared by the enumerators: a property list builder and scan timing."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from protobench.domain.devices import ChannelKind, DeviceInfo, Prop, ScanResult, clean_text

_log = logging.getLogger(__name__)

#: Message id of a scan that failed as a whole (the detail goes to the log).
ERROR_SCAN = "devices.error.scan_failed"
#: Message id of a missing library (pyserial, psutil, pyusb, hidapi not installed).
ERROR_LIBRARY = "devices.error.library_missing"


class PropList:
    """Collects :class:`Prop` items; empty values are skipped (UX102: empty fields hidden)."""

    def __init__(self, source: str) -> None:
        self._source = source
        self._items: list[Prop] = []

    def add(
        self,
        group: str,
        key: str,
        value: object,
        *,
        source: str | None = None,
        enum: bool = False,
    ) -> None:
        """Add one fact unless ``value`` is empty or ``None``."""
        if value is None or isinstance(value, bool):
            text = "" if value is None else ("yes" if value else "no")
            enum = enum or isinstance(value, bool)
        else:
            text = clean_text(value)
        if text:
            self._items.append(Prop(group, key, text, source or self._source, enum))

    def items(self) -> tuple[Prop, ...]:
        """The collected facts in order."""
        return tuple(self._items)


def hex4(value: int | None) -> str:
    """``0x0403`` style id text, or empty."""
    return f"{value:04x}" if value is not None else ""


def timed_scan(
    kind: ChannelKind,
    body: Callable[[], tuple[list[DeviceInfo], list[str]]],
    clock: Callable[[], int] = time.monotonic_ns,
) -> ScanResult:
    """Run ``body`` and wrap its devices and errors; an exception becomes an error entry."""
    try:
        devices, errors = body()
    except ImportError:
        _log.warning("discovery %s: library missing", kind.value, exc_info=True)
        return ScanResult(kind, (), (ERROR_LIBRARY,), clock())
    except Exception as exc:  # noqa: BLE001 - one bad backend must not stop the poller
        _log.warning("discovery %s failed", kind.value, exc_info=True)
        return ScanResult(kind, (), (ERROR_SCAN,), clock(), (type(exc).__name__,))
    return ScanResult(kind, tuple(devices), tuple(errors), clock())
