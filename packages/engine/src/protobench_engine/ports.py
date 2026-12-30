"""Session worker contracts and reconnect policy binding."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from protobench_engine.delivery import SessionDelivery
from protobench_engine.transport import SendRequest
from protobench_transports.transport import ControlOp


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
