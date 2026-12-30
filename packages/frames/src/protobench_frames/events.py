"""Immutable events shared by channel sessions and exchange logs."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import ClassVar, TypeAlias

from protobench_frames.receive import Received


class ChannelState(StrEnum):
    CLOSED = "closed"
    OPENING = "opening"
    OPEN = "open"
    RECONNECTING = "reconnecting"
    CLOSING = "closing"
    STUCK = "stuck"
    FAILED = "failed"


class TxStatus(StrEnum):
    QUEUED = "queued"
    SENT = "sent"
    ANSWERED = "answered"
    TIMEOUT = "timeout"
    ERROR = "error"
    CANCELLED = "cancelled"

    @property
    def terminal(self) -> bool:
        return self is not TxStatus.QUEUED and self is not TxStatus.SENT


class ErrorKey(StrEnum):
    TIMEOUT = "timeout"
    DISCONNECTED = "disconnected"
    WRITE_FAILED = "write_failed"
    CLOSED = "closed"
    CANCELLED = "cancelled"


class ControlEvent:
    """Marker for events delivered without waiting for the bulk tick."""

    control: ClassVar[bool] = True


class BulkEvent:
    """Marker for lossless events batched at 30 Hz for presentation."""

    control: ClassVar[bool] = False


@dataclass(frozen=True, slots=True)
class Rx(BulkEvent):
    t_ns: int
    data: bytes
    peer: str = ""
    local: str = ""
    matched_tx_id: int | None = None
    chunk_id: int = field(default=0, compare=False, repr=False)


@dataclass(frozen=True, slots=True)
class Tx(BulkEvent):
    t_ns: int
    data: bytes
    tx_id: int
    attempt: int = 1
    peer: str = ""
    local: str = ""


@dataclass(frozen=True, slots=True)
class Frame(ControlEvent):
    t_ns: int
    data: bytes
    matched_tx_id: int | None = None
    peer: str = ""
    received: Received | None = None
    chunk_id: int = field(default=0, compare=False, repr=False)


@dataclass(frozen=True, slots=True)
class StateChanged(ControlEvent):
    state: ChannelState


@dataclass(frozen=True, slots=True)
class ChannelError(ControlEvent):
    code: str
    args: tuple[tuple[str, str], ...] = ()
    t_ns: int | None = None


@dataclass(frozen=True, slots=True)
class TransactionDone(ControlEvent):
    tx_id: int
    status: TxStatus
    sent_at_ns: int | None = None
    received_at_ns: int | None = None
    response: bytes | None = None
    error: ErrorKey | None = None


SessionEvent: TypeAlias = ControlEvent | BulkEvent
