"""Ports of device discovery (architecture 6.8): one enumerator per channel type and OS."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from protobench_transports.devices import ChannelKind, ScanResult


class DeviceDiscovery(Protocol):
    """Lists the devices of one channel type.

    ``scan`` blocks and runs in the discovery thread. It never opens a device (A84): opening
    a serial port may toggle DTR and reset a board, and libusb opens USB device nodes to read
    string descriptors.
    """

    @property
    def kind(self) -> ChannelKind:
        """The channel type this enumerator lists."""
        ...

    def scan(self) -> ScanResult:
        """Return every device of :attr:`kind` found now; errors go into the result."""
        ...


type ResultListener = Callable[[ScanResult], None]


class DiscoveryService(Protocol):
    """Runs the enumerators off the GUI thread (A79).

    The presentation layer tells which types are visible; the service scans them once a
    second and on :meth:`refresh`, and hands every result to the listener from its own
    thread (the presentation layer moves it to the GUI thread).
    """

    def set_active(self, kinds: frozenset[ChannelKind]) -> None:
        """Poll ``kinds`` from now on; an empty set pauses polling."""
        ...

    def refresh(self) -> None:
        """Scan the active types now."""
        ...

    def set_listener(self, listener: ResultListener | None) -> None:
        """Receive every scan result; ``None`` drops the listener."""
        ...

    def stop(self, timeout: float = 2.0) -> bool:
        """Stop the thread; return False when it did not end within ``timeout`` seconds."""
        ...
