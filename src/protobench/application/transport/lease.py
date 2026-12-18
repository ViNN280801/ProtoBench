"""Session ownership lease (A67), FIFO cancellation and the manual-send gate."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from protobench.application.transport.session import ChannelSession


class Lease:
    """One owner's access to a session; identity survives reconnect."""

    def __init__(self, session: ChannelSession, owner: str) -> None:
        if not owner.strip():
            raise ValueError("lease owner must not be empty")
        self._session = session
        self.owner = owner
        self.released = False
        self._manual_open = True

    def cancel_all(self) -> None:
        """Cancel this lease's queued and in-flight transactions in FIFO order."""
        if not self.released:
            self._session.cancel_lease(self)

    def set_manual_gate(self, open: bool) -> None:
        """Allow or hold manual sends; experiment sends are a later runner concern."""
        if not self.released:
            self._manual_open = open

    @property
    def manual_open(self) -> bool:
        return self._manual_open and not self.released

    def release(self) -> None:
        if self.released:
            return
        self.cancel_all()
        self.released = True
        self._session.release_lease(self)
