"""Debounced TLS file validation. Only the latest edit can affect the form."""

from __future__ import annotations

import queue
import threading

from PySide6.QtCore import QObject, QTimer, Signal

from protobench.application.transport.ports import TlsFileCheck
from protobench.domain.network import TlsSettings

type _Issue = tuple[str, str] | None
type _Result = tuple[int, _Issue]


def _run_check(
    check: TlsFileCheck,
    tls: TlsSettings,
    role: str,
    password: str | None,
    generation: int,
    results: queue.SimpleQueue[_Result],
) -> None:
    # Never retain a widget or pass an exception, path or credential to the GUI.
    try:
        issue = check(tls, role, password)
    except Exception:
        issue = ("cert", "network.error.tls_file_unreadable")
    results.put((generation, issue))


class TlsValidation(QObject):
    """One active check and one replaceable pending edit per panel. No join on disposal."""

    finished = Signal()

    def __init__(self, check: TlsFileCheck, parent: QObject) -> None:
        super().__init__(parent)
        self._check = check
        self._results: queue.SimpleQueue[_Result] = queue.SimpleQueue()
        self._generation = 0
        self._running = False
        self._pending: tuple[TlsSettings, str, str | None] | None = None
        self.issue: _Issue = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._tick)

    def update(self, tls: TlsSettings | None, role: str, password: str) -> None:
        self._generation += 1
        self._pending = None
        self.issue = None
        if tls is None or not tls.enabled:
            return
        server = role == "server"
        custom_ca = tls.ca_source == "custom" and (
            tls.client_auth != "none" if server else tls.verify == "verify"
        )
        if not (server or tls.present_client_cert or custom_ca):
            return
        self.issue = ("", "network.error.tls_checking")
        self._pending = (
            tls,
            role,
            (password or None) if server or tls.present_client_cert else None,
        )
        self._timer.start(120)

    def _tick(self) -> None:
        if self._running:
            try:
                generation, issue = self._results.get_nowait()
            except queue.Empty:
                self._timer.start(30)
                return
            self._running = False
            if generation == self._generation:
                self.issue = issue
                self.finished.emit()
                return
        if self._pending is None:
            return
        tls, role, password = self._pending
        self._pending = None
        self._running = True
        threading.Thread(
            target=_run_check,
            args=(self._check, tls, role, password, self._generation, self._results),
            name="protobench-tls-check",
            daemon=True,
        ).start()
        self._timer.start(30)
