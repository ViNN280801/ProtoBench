"""Transport value objects, state names and immutable session events."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, ClassVar, TypeAlias

from protobench.domain.network import TlsNegotiated, check_peer_text


if TYPE_CHECKING:
    from protobench.domain.receive import ReceivePlan, Received, ResponsePlan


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
class Chunk:
    """One received unit: a frame for streams or one datagram, with its peer if any."""

    data: bytes
    frame_complete: bool = True
    peer: str = ""
    wire: bytes | None = None
    local: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.data, bytes):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError("chunk data must be bytes")
        if not isinstance(self.frame_complete, bool):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError("frame_complete must be bool")
        if self.peer:
            check_peer_text(self.peer)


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
class RecordedValue(BulkEvent):
    t_ns: int
    series_id: str
    value: float

    def __post_init__(self) -> None:
        if not math.isfinite(self.value):
            raise ValueError("recorded value must be finite")


@dataclass(frozen=True, slots=True)
class Stats(BulkEvent):
    t_ns: int
    rx_bytes: int
    tx_bytes: int
    rx_frames: int
    tx_frames: int


@dataclass(frozen=True, slots=True)
class StateChanged(ControlEvent):
    state: ChannelState


@dataclass(frozen=True, slots=True)
class ChannelError(ControlEvent):
    code: str
    args: tuple[tuple[str, str], ...] = ()
    t_ns: int | None = None


@dataclass(frozen=True, slots=True)
class TransactionSent(ControlEvent):
    tx_id: int
    sent_at_ns: int
    attempt: int = 1


@dataclass(frozen=True, slots=True)
class TransactionDone(ControlEvent):
    tx_id: int
    status: TxStatus
    sent_at_ns: int | None = None
    received_at_ns: int | None = None
    response: bytes | None = None
    error: ErrorKey | None = None


@dataclass(frozen=True, slots=True)
class LateResponse(ControlEvent):
    tx_id: int
    t_ns: int
    data: bytes


@dataclass(frozen=True, slots=True)
class LineStates:
    cts: bool | None = None
    dsr: bool | None = None
    ri: bool | None = None
    cd: bool | None = None


@dataclass(frozen=True, slots=True)
class LineStatesChanged(ControlEvent):
    states: LineStates


@dataclass(frozen=True, slots=True)
class PeersChanged(ControlEvent):
    """Connected peers of a TCP server, sorted; other backends never emit it."""

    peers: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.peers, tuple):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError("peers must be a tuple")
        for peer in self.peers:
            check_peer_text(peer)


@dataclass(frozen=True, slots=True)
class TlsNegotiatedChanged(ControlEvent):
    """The TLS version and cipher of the current connection, or ``None`` when plain."""

    negotiated: TlsNegotiated | None = None

    def __post_init__(self) -> None:
        if self.negotiated is not None and not isinstance(  # pyright: ignore[reportUnnecessaryIsInstance]
            self.negotiated, TlsNegotiated
        ):
            raise ValueError("negotiated TLS info has the wrong type")


@dataclass(frozen=True, slots=True)
class SessionClosed(ControlEvent):
    pass


SessionEvent: TypeAlias = ControlEvent | BulkEvent


class ControlKind(StrEnum):
    DTR = "dtr"
    RTS = "rts"
    BREAK = "break"


@dataclass(frozen=True, slots=True)
class ControlOp:
    kind: ControlKind
    value: bool = False
    duration_ms: int = 250

    def __post_init__(self) -> None:
        if not 1 <= self.duration_ms <= 60_000:
            raise ValueError("break duration is out of range")


@dataclass(frozen=True, slots=True)
class SendRequest:
    tx_id: int
    data: bytes
    at_ns: int | None = None
    expect_response: bool = False
    timeout_ms: int | None = None
    retries: int = 0
    command_id: str | None = None
    target: str | None = None
    receive: ReceivePlan | ResponsePlan | None = None

    def __post_init__(self) -> None:
        if self.tx_id < 1 or not isinstance(self.data, bytes):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError("invalid transaction or payload")
        if self.at_ns is not None and self.at_ns < 0:
            raise ValueError("at_ns must not be negative")
        if self.timeout_ms is not None and self.timeout_ms <= 0:
            raise ValueError("timeout_ms must be positive")
        if self.timeout_ms is None and self.expect_response:
            raise ValueError("a response request needs timeout_ms")
        if self.receive is not None and not self.expect_response:
            raise ValueError("a receive plan needs an outstanding request")
        if not 0 <= self.retries <= 100:
            raise ValueError("retry count is out of range")
        if self.target is not None:
            check_peer_text(self.target)
