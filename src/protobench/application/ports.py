"""Ports: what the application needs from the outside, as ``typing.Protocol``."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from enum import StrEnum
from pathlib import Path
from typing import Protocol, runtime_checkable

from protobench.domain.expr import Value
from protobench.domain.model.protocol import Overrides
from protobench.domain.transport import TxStatus


class SyncStatus(StrEnum):
    """The outcome of :meth:`SettingsStore.sync`."""

    OK = "ok"
    ACCESS_ERROR = "access_error"  # the file could not be written or read (disk full, read-only)
    FORMAT_ERROR = "format_error"  # the file is not valid for the store


class SettingsStore(Protocol):
    """A flat text store keyed by ``group/sub/key`` (``QSettings`` in production)."""

    def read(self, name: str) -> str | None:
        """Return the stored text or ``None`` when absent or not text."""
        ...

    def write(self, name: str, text: str) -> None:
        """Store ``text`` under ``name``."""
        ...

    def remove(self, name: str) -> None:
        """Remove ``name`` when present."""
        ...

    def names(self) -> list[str]:
        """Return every stored name."""
        ...

    def sync(self) -> SyncStatus:
        """Flush pending writes to the backing file and say whether that worked.

        A failure does not raise: the in-memory values stay, and the caller decides how to
        tell the user.
        """
        ...


class ProfileFile(Protocol):
    """Reads and writes a settings profile file (the INI pre-parser in production)."""

    def load(self, path: Path) -> dict[str, str]:
        """Return the entries of ``path``; raise ``ProfileFormatError`` on a refused file."""
        ...

    def save(self, path: Path, entries: Mapping[str, str]) -> None:
        """Write ``entries`` to ``path`` atomically; raise ``OSError`` on failure."""
        ...


class Clock(Protocol):
    """One process monotonic clock in integer ns (D1: ``perf_counter_ns``)."""

    def monotonic_ns(self) -> int:
        """Current monotonic timestamp in nanoseconds."""
        ...


class TimerHandle(Protocol):
    """A scheduled timer callback that can be cancelled."""

    def cancel(self) -> None:
        """Cancel the callback if it has not run yet."""
        ...


class Timer(Protocol):
    """GUI-thread timer port (AD 7.4): ``call_at`` schedules a callback on the driving thread."""

    def call_at(self, t_ns: int, cb: Callable[[], None]) -> TimerHandle:
        """Schedule ``cb`` on the GUI thread at monotonic ``t_ns``."""
        ...


class TransactionHandle(Protocol):
    """One run transaction as seen by the program service (AD 7.4)."""

    @property
    def tx_id(self) -> int:
        """Backend transaction identifier."""
        ...

    @property
    def status(self) -> TxStatus:
        """Current transaction status."""
        ...

    @property
    def values(self) -> Mapping[str, Value]:
        """Decoded response values by field id (empty if not answered)."""
        ...

    def on_done(self, cb: Callable[[TransactionHandle], None]) -> None:
        """Register a completion callback (may be immediate if already done)."""
        ...

    def cancel(self) -> None:
        """Cancel the transaction."""
        ...


@runtime_checkable
class SessionHandle(Protocol):
    """Experiment-layer session port (AD 7.4) with pinned snapshot send support.

    ``snapshot`` carries the exact immutable protocol snapshot pinned by
    ``ProgramService`` at run start (A44, D7) so a mid-run protocol edit cannot
    change frame or parameter resolution of an active run. ``at_ns`` is honoured
    by the session worker (A72), never by sleeping on the GUI thread.
    """

    session_id: str

    def protocol(self) -> object:
        """Current immutable protocol snapshot/snapshot metadata."""
        ...

    def send(
        self,
        command_id: str,
        params: Mapping[str, Value],
        *,
        at_ns: int | None = None,
        timeout_ms: int | None = None,
        expect_response: bool = True,
        override: Overrides | None = None,
        snapshot: object | None = None,
    ) -> TransactionHandle:
        """Submit a command to the session worker and return its transaction."""
        ...

    def release(self) -> None:
        """Release the run lease (idempotent; called after cleanup and on close)."""
        ...
