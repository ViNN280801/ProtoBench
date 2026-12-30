"""Application worker and session policy, with the shared backend contracts."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from protobench_transports.ports import (
    Backend as Backend,
    Clock as Clock,
    DatagramBackend as DatagramBackend,
    EndpointBackend as EndpointBackend,
    ImmediateReplyBackend as ImmediateReplyBackend,
    InterruptibleWriteBackend as InterruptibleWriteBackend,
    LineStateBackend as LineStateBackend,
    PartialWrite as PartialWrite,
    PeerBackend as PeerBackend,
    PeerWriteBackend as PeerWriteBackend,
    ReconnectGuard as ReconnectGuard,
    ReplyPeerBackend as ReplyPeerBackend,
    TcpServerStatus as TcpServerStatus,
    TlsFileCheck as TlsFileCheck,
    TlsInfoBackend as TlsInfoBackend,
    UncertainWrite as UncertainWrite,
    WireBackend as WireBackend,
    WriteNotStarted as WriteNotStarted,
)
from protobench.application.transport.delivery import SessionDelivery
from protobench.domain.network import (
    NetworkError as NetworkError,
    TlsNegotiated as TlsNegotiated,
    TlsSettings as TlsSettings,
)
from protobench.domain.transport import (
    Chunk as Chunk,
    ControlOp as ControlOp,
    LineStates as LineStates,
    SendRequest,
)


class ChannelWorkerPort(Protocol):
    def start(self) -> None: ...

    def submit(self, request: SendRequest) -> None: ...

    def cancel(self, tx_id: int) -> None: ...

    def control(self, op: ControlOp) -> None: ...

    def reconnect(self) -> None: ...

    def set_reconnect_enabled(self, enabled: bool) -> None: ...

    def close(self) -> None: ...

    def is_alive(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class WorkerBinding:
    """Session policy from the same settings snapshot used to create the backend."""

    worker: ChannelWorkerPort
    auto_reconnect: bool = False
    target_required: bool = False


type WorkerFactory = Callable[[SessionDelivery], ChannelWorkerPort | WorkerBinding]
