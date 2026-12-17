"""The discovery thread (A79): scans the visible channel types once a second and on demand.

The thread starts with the first active type and sleeps without a timeout while no type is
active. Results go to the listener from this thread; the presentation layer moves them to
the GUI thread. ``stop`` is bounded: a scan that hangs in the OS leaves a daemon thread
behind instead of freezing the window (quality gates 7).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping

from protobench.application.devices.ports import DeviceDiscovery, ResultListener
from protobench.domain.devices import KIND_ORDER, ChannelKind, ScanResult
from protobench.infrastructure.discovery.common import ERROR_SCAN

_log = logging.getLogger(__name__)

#: Poll period while a list is visible (A79).
POLL_SECONDS = 1.0


class DiscoveryPoller:
    """Implements :class:`protobench.application.devices.ports.DiscoveryService`."""

    def __init__(
        self,
        discoveries: Mapping[ChannelKind, DeviceDiscovery],
        interval: float = POLL_SECONDS,
        clock: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        self._discoveries = dict(discoveries)
        self._interval = interval
        self._clock = clock
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stopping = False
        self._active: frozenset[ChannelKind] = frozenset()
        self._listener: ResultListener | None = None
        self._thread: threading.Thread | None = None
        self._scans = 0

    @property
    def kinds(self) -> frozenset[ChannelKind]:
        """Channel types this poller can scan."""
        return frozenset(self._discoveries)

    @property
    def scans(self) -> int:
        """Number of scans run so far (tests and the status bar)."""
        return self._scans

    @property
    def running(self) -> bool:
        """True while the thread is alive."""
        return self._thread is not None and self._thread.is_alive()

    def set_active(self, kinds: frozenset[ChannelKind]) -> None:
        with self._lock:
            if self._stopping:
                return
            changed = kinds != self._active
            self._active = frozenset(k for k in kinds if k in self._discoveries)
            if self._active and self._thread is None:
                self._thread = threading.Thread(
                    target=self._run, name="protobench-discovery", daemon=True
                )
                self._thread.start()
        if changed:
            self._wake.set()

    def refresh(self) -> None:
        self._wake.set()

    def set_listener(self, listener: ResultListener | None) -> None:
        with self._lock:
            self._listener = listener

    def stop(self, timeout: float = 2.0) -> bool:
        with self._lock:
            self._stopping = True
            self._listener = None
            thread = self._thread
        self._wake.set()
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def scan_once(self, kind: ChannelKind) -> ScanResult:
        """Run one scan of ``kind`` in the calling thread; never raises."""
        discovery = self._discoveries[kind]
        try:
            result = discovery.scan()
        except Exception as exc:  # noqa: BLE001 - one bad backend must not stop the poller
            _log.warning("discovery %s raised", kind.value, exc_info=True)
            result = ScanResult(kind, (), (ERROR_SCAN,), self._clock(), (type(exc).__name__,))
        self._scans += 1
        return result

    def _is_stopping(self) -> bool:
        return self._stopping

    def _run(self) -> None:
        while True:
            with self._lock:
                if self._is_stopping():
                    return
                self._wake.clear()
                kinds = [k for k in KIND_ORDER if k in self._active]
            for kind in kinds:
                result = self.scan_once(kind)
                with self._lock:
                    if self._is_stopping():
                        return
                    listener = self._listener
                if listener is not None:
                    try:
                        listener(result)
                    except Exception:  # noqa: BLE001 - a listener bug must not end the thread
                        _log.exception("discovery listener failed")
            self._wake.wait(self._interval if kinds else None)
