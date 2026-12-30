"""Timer and session contracts for driving programs on a single thread."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Protocol, runtime_checkable

from protobench_engine.transport import TxStatus
from protobench_frames.expr import Value
from protobench_frames.model.protocol import Overrides
from protobench_transports.ports import Clock as Clock


class TimerHandle(Protocol):
    """A scheduled timer callback that can be cancelled."""

    def cancel(self) -> None:
        """Cancel the callback if it has not run yet."""
        ...


class Timer(Protocol):
    """Schedule callbacks on the thread that drives the program."""

    def call_at(self, t_ns: int, cb: Callable[[], None]) -> TimerHandle:
        """Schedule ``cb`` on the driving thread at monotonic ``t_ns``."""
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
    by the session worker (A72), never by sleeping on the driving thread.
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
