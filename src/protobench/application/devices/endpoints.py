"""The "device list" of a TCP client and of UDP targets (A81, UX105): saved endpoints.

No network discovery: the list is the endpoints the user named (alias records of the
``endpoint`` tier) and, later, the endpoints of profiles and the connection history.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable

from protobench.domain.devices import ChannelKind, DeviceInfo, DeviceKey, Prop, ScanResult
from protobench.application.devices.aliases import AliasRegistry

_ENDPOINT = re.compile(r"^(?P<host>\[[0-9a-fA-F:.]+\]|[^:\s]+|[0-9a-fA-F:]+):(?P<port>\d{1,5})$")


def parse_endpoint(text: str) -> tuple[str, int] | None:
    """``host:port`` (IPv6 in brackets) as (host, port); ``None`` when it is not one."""
    match = _ENDPOINT.match(text.strip())
    if not match:
        return None
    port = int(match.group("port"))
    if not 0 < port < 65536:
        return None
    host = match.group("host").strip("[]")
    return (host, port) if host else None


class EndpointDiscovery:
    """Lists saved endpoints of ``kind`` from the registry returned by ``registry``."""

    def __init__(
        self,
        kind: ChannelKind,
        registry: Callable[[], AliasRegistry],
        history: Callable[[], Iterable[DeviceKey]] = lambda: (),
        clock: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        self._kind = kind
        self._registry = registry
        self._history = history
        self._clock = clock

    @property
    def kind(self) -> ChannelKind:
        return self._kind

    def scan(self) -> ScanResult:
        keys: list[DeviceKey] = []
        sources: dict[DeviceKey, str] = {}
        for record in self._registry().records(self._kind):
            if record.key.tier == "endpoint":
                keys.append(record.key)
                sources[record.key] = "alias"
        for key in self._history():
            if key.tier == "endpoint" and key not in sources:
                keys.append(key)
                sources[key] = "history"
        devices = tuple(
            DeviceInfo(
                kind=self._kind,
                keys=(key,),
                system_name=key.value,
                open_target=key.value,
                properties=(
                    Prop("identity", "endpoint", key.value, "protobench"),
                    Prop("identity", "list_source", sources[key], "protobench", True),
                ),
            )
            for key in keys
        )
        return ScanResult(self._kind, devices, (), self._clock())
