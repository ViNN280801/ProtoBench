"""Ports between the Qt-free session and blocking transport infrastructure."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol, runtime_checkable

from protobench.application.transport.delivery import SessionDelivery
from protobench.domain.transport import Chunk, ControlOp, LineStates, SendRequest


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
class LineStateBackend(Protocol):
    def line_states(self) -> LineStates: ...


class ChannelWorkerPort(Protocol):
    def start(self) -> None: ...

    def submit(self, request: SendRequest) -> None: ...

    def cancel(self, tx_id: int) -> None: ...

    def control(self, op: ControlOp) -> None: ...

    def reconnect(self) -> None: ...

    def set_reconnect_enabled(self, enabled: bool) -> None: ...

    def close(self) -> None: ...

    def is_alive(self) -> bool: ...


type WorkerFactory = Callable[[SessionDelivery], ChannelWorkerPort]
