"""Compatibility imports for :mod:`protobench_transports.network_capabilities`."""

from protobench_transports.capabilities import Capability as Capability
from protobench_transports.network import (
    DEFAULT_KEEPALIVE_COUNT as DEFAULT_KEEPALIVE_COUNT,
    TcpSettings as TcpSettings,
    UdpSettings as UdpSettings,
)
from protobench_transports.network_capabilities import (
    NetworkCapabilities as NetworkCapabilities,
    network_capabilities_for as network_capabilities_for,
    tcp_capability_reason as tcp_capability_reason,
    udp_capability_reason as udp_capability_reason,
)
