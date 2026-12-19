"""TCP socket and UDP multicast options that each operating system can apply.

TCP server caps (maximum clients, per-client buffer) are product rules and are not here.
"""

from __future__ import annotations

from dataclasses import dataclass

from protobench.domain.capabilities import Capability
from protobench.domain.network import DEFAULT_KEEPALIVE_COUNT, TcpSettings, UdpSettings


@dataclass(frozen=True, slots=True)
class NetworkCapabilities:
    """Per-OS socket option facts; a disabled one carries the reason key."""

    keepalive_tuning: Capability
    keepalive_count: Capability
    reuse_port: Capability
    multicast: Capability


def network_capabilities_for(platform: str) -> NetworkCapabilities:
    """Static facts: Windows tunes keep-alive through SIO_KEEPALIVE_VALS without a count and
    has no SO_REUSEPORT; Linux and macOS apply every option of product sections 3.2-3.3."""
    windows = platform == "win32"
    known = windows or platform.startswith("linux") or platform == "darwin"
    unknown = Capability(False, "network.capability.platform_unsupported")
    return NetworkCapabilities(
        keepalive_tuning=Capability(True) if known else unknown,
        keepalive_count=(
            Capability(True)
            if known and not windows
            else Capability(False, "network.capability.keepalive_count_windows")
            if windows
            else unknown
        ),
        reuse_port=(
            Capability(True)
            if known and not windows
            else Capability(False, "network.capability.reuse_port_windows")
            if windows
            else unknown
        ),
        multicast=Capability(True) if known else unknown,
    )


def tcp_capability_reason(settings: TcpSettings, platform: str) -> str:
    """The first reason the TCP settings cannot be applied on this OS, or an empty string."""
    caps = network_capabilities_for(platform)
    if (
        settings.keepalive
        and settings.keepalive_count != DEFAULT_KEEPALIVE_COUNT
        and not caps.keepalive_count.supported
    ):
        return caps.keepalive_count.reason_key
    return ""


def udp_capability_reason(settings: UdpSettings, platform: str) -> str:
    """The first reason the UDP settings cannot be applied on this OS, or an empty string."""
    caps = network_capabilities_for(platform)
    if settings.reuse_port and not caps.reuse_port.supported:
        return caps.reuse_port.reason_key
    if settings.multicast_groups and not caps.multicast.supported:
        return caps.multicast.reason_key
    return ""
