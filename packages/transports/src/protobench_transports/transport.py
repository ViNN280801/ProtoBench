"""Byte transfers and serial line controls shared by transport backends."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from protobench_transports.network import check_peer_text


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
class LineStates:
    cts: bool | None = None
    dsr: bool | None = None
    ri: bool | None = None
    cd: bool | None = None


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
