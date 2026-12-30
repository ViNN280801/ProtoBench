"""Compatibility imports for :mod:`protobench_engine.ports`."""

from protobench_engine.ports import (
    ChannelWorkerPort as ChannelWorkerPort,
    WorkerBinding as WorkerBinding,
    WorkerFactory as WorkerFactory,
)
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
from protobench_transports.network import (
    NetworkError as NetworkError,
    TlsNegotiated as TlsNegotiated,
    TlsSettings as TlsSettings,
)
from protobench_engine.transport import (
    Chunk as Chunk,
    ControlOp as ControlOp,
    LineStates as LineStates,
    SendRequest as SendRequest,
)
