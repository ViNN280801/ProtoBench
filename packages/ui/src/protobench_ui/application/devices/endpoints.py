"""The "device list" of a TCP client and of UDP targets (A81, UX105): saved endpoints.

No network discovery: the list is the endpoints the user named (alias records of the
``endpoint`` tier) and, later, the endpoints of profiles and the connection history.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable

from protobench_transports.devices import ChannelKind, DeviceInfo, DeviceKey, Prop, ScanResult
from protobench_ui.application.devices.aliases import DEVICE_HISTORY, AliasRegistry
from protobench_ui.application.settings.facade import Settings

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


def endpoint_text(key: DeviceKey) -> str:
    """The canonical host:port display of an endpoint key, with IPv6 in brackets."""
    host, separator, port = key.value.rpartition(":")
    if separator and port.isascii() and port.isdigit() and ":" in host:
        return f"[{host.strip('[]')}]:{port}"
    return key.value


class DeviceHistory:
    """Recently entered serial paths and network targets through the settings facade."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def keys(self, kind: ChannelKind) -> tuple[DeviceKey, ...]:
        """History keys of one channel type, most recently entered first."""
        return tuple(key for found, key in self._entries() if found == kind)

    def add(self, kind: ChannelKind, key: DeviceKey) -> None:
        """Add or promote a valid manual target and persist the bounded history."""
        if not self._accepts(kind, key):
            raise ValueError("device key does not fit the channel history")
        entries = [item for item in self._entries() if item != (kind, key)]
        entries.insert(0, (kind, key))
        self._settings.set(
            DEVICE_HISTORY,
            tuple(self._encode(found, found_key) for found, found_key in entries[:64]),
        )

    def _entries(self) -> tuple[tuple[ChannelKind, DeviceKey], ...]:
        out: list[tuple[ChannelKind, DeviceKey]] = []
        for stored in self._settings.get(DEVICE_HISTORY):
            kind_text, separator, encoded = stored.partition("|")
            tier, tier_separator, value = encoded.partition(":")
            try:
                kind = ChannelKind(kind_text)
                key = DeviceKey(tier, value)  # type: ignore[arg-type]
            except ValueError:
                continue
            if separator and tier_separator and self._accepts(kind, key):
                out.append((kind, key))
        return tuple(out)

    @staticmethod
    def _accepts(kind: ChannelKind, key: DeviceKey) -> bool:
        if kind == ChannelKind.SERIAL:
            return key.tier == "path"
        if kind not in (ChannelKind.TCP_CLIENT, ChannelKind.UDP) or key.tier != "endpoint":
            return False
        return parse_endpoint(endpoint_text(key)) is not None

    @staticmethod
    def _encode(kind: ChannelKind, key: DeviceKey) -> str:
        return f"{kind.value}|{key.tier}:{key.value}"


def _history_device(kind: ChannelKind, key: DeviceKey) -> DeviceInfo:
    endpoint = key.tier == "endpoint"
    name = endpoint_text(key) if endpoint else key.value
    return DeviceInfo(
        kind=kind,
        keys=(key,),
        system_name=name,
        open_target=name,
        properties=(
            Prop("identity", "endpoint" if endpoint else "device", name, "protobench"),
            Prop("identity", "list_source", "history", "protobench", True),
        ),
    )


def merge_history(scan: ScanResult, history: Iterable[DeviceKey]) -> ScanResult:
    """Add manual targets that are not already in the scan."""
    devices = list(scan.devices)
    known = {key for info in devices for key in info.keys}
    for key in history:
        if key not in known:
            devices.append(_history_device(scan.kind, key))
            known.add(key)
    return ScanResult(scan.kind, tuple(devices), scan.errors, scan.t_ns, scan.details)


def merge_interface_identities(scan: ScanResult, ethernet: ScanResult | None) -> ScanResult:
    """Group local addresses by interface and use its MAC/OS identity instead of its IP."""
    if scan.kind not in (ChannelKind.TCP_SERVER, ChannelKind.UDP):
        return scan
    network = {
        (info.prop("if_name") or info.system_name): info
        for info in (ethernet.devices if ethernet is not None else ())
    }
    out: list[DeviceInfo] = []
    by_name: dict[str, list[DeviceInfo]] = {}
    for info in scan.devices:
        name = info.prop("if_name")
        if not name or name == "any":
            out.append(info)
            continue
        by_name.setdefault(name, []).append(info)
    for name, addresses in by_name.items():
        first = addresses[0]
        identity = network.get(name)
        keys = (
            identity.keys if identity is not None and identity.keys else (DeviceKey("os_id", name),)
        )
        properties = tuple(
            dict.fromkeys(
                prop
                for info in (*addresses, *((identity,) if identity is not None else ()))
                for prop in info.properties
            )
        )
        warnings = tuple(
            dict.fromkeys(
                warning
                for info in (*addresses, *((identity,) if identity is not None else ()))
                for warning in info.warnings
                if warning not in ("devices.warning.no_npcap", "devices.warning.no_raw_privilege")
            )
        )
        out.append(
            DeviceInfo(
                kind=scan.kind,
                keys=keys,
                system_name=name,
                open_target=first.open_target,
                description=", ".join(info.open_target for info in addresses),
                properties=properties,
                warnings=warnings,
            )
        )
    return ScanResult(scan.kind, tuple(out), scan.errors, scan.t_ns, scan.details)
