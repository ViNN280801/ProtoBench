"""Read-only interface records shared by UDP and network discovery."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol


class AddrInfo(Protocol):
    """psutil ``snicaddr`` (a named tuple: read-only fields)."""

    @property
    def family(self) -> int: ...
    @property
    def address(self) -> str: ...
    @property
    def netmask(self) -> str | None: ...
    @property
    def broadcast(self) -> str | None: ...


class StatsInfo(Protocol):
    """psutil ``snicstats`` (7.x has ``flags``)."""

    @property
    def isup(self) -> bool: ...
    @property
    def duplex(self) -> int: ...
    @property
    def speed(self) -> int: ...
    @property
    def mtu(self) -> int: ...


@dataclass(frozen=True, slots=True)
class NetSnapshot:
    """One read of the interface tables."""

    addrs: Mapping[str, Sequence[AddrInfo]]
    stats: Mapping[str, StatsInfo]
    link_family: int | None = None
    guids: Mapping[str, str] | None = None
    npcap: bool | None = None
