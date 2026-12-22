"""Ports between the Qt-free session and blocking transport infrastructure."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from protobench.application.transport.delivery import SessionDelivery
from protobench.domain.network import TlsNegotiated, TlsSettings
from protobench.domain.transport import Chunk, ControlOp, LineStates, SendRequest


#: A local TLS file check returns the affected field and reason key, or no issue.
type TlsFileCheck = Callable[[TlsSettings, str, str | None], tuple[str, str] | None]


class Clock(Protocol):
    def monotonic_ns(self) -> int: ...


class Backend(Protocol):
    """A backend is confined to its worker, except for thread-safe ``cancel``."""

    def open(self) -> None: ...

    def read(self, max_bytes: int, timeout_s: float) -> Chunk | None: ...

    def write(self, data: bytes, timeout_s: float) -> int: ...

    def control(self, op: ControlOp) -> None: ...

    def cancel(self) -> None: ...

    def close(self) -> None: ...


@runtime_checkable
class EndpointBackend(Protocol):
    def endpoints(self) -> tuple[str, str]: ...


@runtime_checkable
class DatagramBackend(Protocol):
    """Each write is a datagram, including an empty payload."""

    @property
    def datagram(self) -> bool: ...


@runtime_checkable
class ReplyPeerBackend(Protocol):
    """Snapshot the expected unicast sender after a write. None for a group."""

    def reply_peer(self) -> str | None: ...


@runtime_checkable
class PeerWriteBackend(Protocol):
    """Report bytes accepted by each local socket independently of the group outcome."""

    def write_to_peers(
        self, data: bytes, timeout_s: float, report: Callable[[str, int], None]
    ) -> int: ...


@runtime_checkable
class TcpServerStatus(Protocol):
    @property
    def setup_failures(self) -> int: ...

    @property
    def handshake_failures(self) -> int: ...


@runtime_checkable
class LineStateBackend(Protocol):
    def line_states(self) -> LineStates: ...


@runtime_checkable
class PeerBackend(Protocol):
    """A backend that can address one peer and reports its connected peers (TCP server)."""

    def set_target(self, peer: str | None) -> None: ...

    def peers(self) -> tuple[str, ...]: ...


@runtime_checkable
class TlsInfoBackend(Protocol):
    """A backend that reports what its TLS handshake negotiated."""

    def tls_info(self) -> TlsNegotiated | None: ...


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
