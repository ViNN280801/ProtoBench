"""Moves discovery results to the GUI thread and decides which types are polled (A79).

Every visible connection panel tells the bridge which type it shows; the bridge polls the
union of them. While a type drop-down is open, every type is polled so that the drop-down
can show how many devices of each type were found (UX107).
"""

from __future__ import annotations

import time
from collections.abc import Callable

from PySide6.QtCore import QObject, Signal

from protobench_ui.application.devices.aliases import AliasBook
from protobench_ui.application.devices.ports import DiscoveryService
from protobench_transports.devices import KIND_ORDER, ChannelKind, ScanResult


class DiscoveryBridge(QObject):
    """Owns the subscription to the discovery service for the whole window."""

    result = Signal(object)  # ScanResult, delivered in the GUI thread
    _arrived = Signal(object)

    def __init__(
        self,
        service: DiscoveryService | None,
        aliases: AliasBook | None,
        clock: Callable[[], float] = time.time,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._aliases = aliases
        self._clock = clock
        self._wanted: dict[int, ChannelKind] = {}
        self._all_types = 0
        self._stopped = False
        self._last: dict[ChannelKind, ScanResult] = {}
        self._arrived.connect(self._deliver)
        if service is not None:
            service.set_listener(self._arrived.emit)

    @property
    def aliases(self) -> AliasBook | None:
        """The alias book, when the program has one (absent in some tests)."""
        return self._aliases

    @property
    def available(self) -> bool:
        """True when a discovery service is connected."""
        return self._service is not None

    def last(self, kind: ChannelKind) -> ScanResult | None:
        """The latest result of ``kind``."""
        return self._last.get(kind)

    def want(self, owner: int, kind: ChannelKind | None) -> None:
        """Panel ``owner`` shows ``kind`` (``None``: hidden or no type)."""
        if kind is None:
            self._wanted.pop(owner, None)
        else:
            self._wanted[owner] = kind
        self._apply()

    def want_all(self, on: bool) -> None:
        """A type drop-down opened (``True``) or closed."""
        self._all_types = max(0, self._all_types + (1 if on else -1))
        self._apply()

    def refresh(self) -> None:
        """Scan the polled types now (the refresh button)."""
        if self._service is not None:
            self._service.refresh()

    def stop(self) -> None:
        """Ignore late results, join the producer, then flush aliases once."""
        if self._stopped:
            return
        self._stopped = True
        if self._service is not None:
            self._service.set_listener(None)
            self._service.set_active(frozenset())
            self._service.stop(1.0)
        if self._aliases is not None:
            self._aliases.flush()

    def _apply(self) -> None:
        if self._service is None or self._stopped:
            return
        kinds = frozenset(KIND_ORDER) if self._all_types else frozenset(self._wanted.values())
        if any(kind in (ChannelKind.TCP_SERVER, ChannelKind.UDP) for kind in kinds):
            kinds = kinds | {ChannelKind.ETHERNET}
        self._service.set_active(kinds)

    def _deliver(self, scan: object) -> None:
        if self._stopped or not isinstance(scan, ScanResult):
            return
        self._last[scan.kind] = scan
        if self._aliases is not None:
            keys = [key for info in scan.devices for key in info.keys]
            self._aliases.observe(scan.kind, keys, int(self._clock()))
        self.result.emit(scan)
