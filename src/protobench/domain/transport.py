"""Transport value objects, state names and immutable session events."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from protobench_observation.events import (
    BulkEvent as BulkEvent,
    ChannelError as ChannelError,
    ChannelState as ChannelState,
    ControlEvent as ControlEvent,
    ErrorKey as ErrorKey,
    Frame as Frame,
    Rx as Rx,
    SessionEvent as SessionEvent,
    StateChanged as StateChanged,
    TransactionDone as TransactionDone,
    Tx as Tx,
    TxStatus as TxStatus,
)
from protobench_transports.transport import (
    Chunk as Chunk,
    ControlKind as ControlKind,
    ControlOp as ControlOp,
    LineStates as LineStates,
)
from protobench.domain.network import TlsNegotiated, check_peer_text


if TYPE_CHECKING:
    from protobench.domain.receive import ReceivePlan, ResponsePlan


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
class TransactionSent(ControlEvent):
    tx_id: int
    sent_at_ns: int
    attempt: int = 1


@dataclass(frozen=True, slots=True)
class LateResponse(ControlEvent):
    tx_id: int
    t_ns: int
    data: bytes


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
