"""Transport contracts, channel settings and deterministic loopback simulation."""

from protobench_core import ChannelKind
from protobench_transports.capabilities import Capability
from protobench_transports.clock import PerfCounterClock
from protobench_transports.devices import DeviceInfo, DeviceKey, KeyTier, Prop, ScanResult
from protobench_transports.ethernet_settings import EthernetSettings
from protobench_transports.location import UsbLocation
from protobench_transports.loopback import LoopbackBackend
from protobench_transports.network import (
    NetworkError,
    RequestError,
    TcpSettings,
    TlsNegotiated,
    TlsSettings,
    UdpSettings,
)
from protobench_transports.network_capabilities import (
    NetworkCapabilities,
    network_capabilities_for,
    tcp_capability_reason,
    udp_capability_reason,
)
from protobench_transports.ports import (
    Backend,
    Clock,
    DatagramBackend,
    EndpointBackend,
    ImmediateReplyBackend,
    InterruptibleWriteBackend,
    LineStateBackend,
    PartialWrite,
    PeerBackend,
    PeerWriteBackend,
    ReconnectGuard,
    ReplyPeerBackend,
    TcpServerStatus,
    TlsFileCheck,
    TlsInfoBackend,
    UncertainWrite,
    WireBackend,
    WriteNotStarted,
)
from protobench_transports.serial_capabilities import SerialCapabilities, serial_capability_reason
from protobench_transports.serial_settings import SerialSettings
from protobench_transports.simulator import Device, Echo, Faults, Perfect, Register, Scheduler
from protobench_transports.transport import Chunk, ControlKind, ControlOp, LineStates
from protobench_transports.usb_settings import HidSettings, UsbSettings, match_usb_device

__all__ = [
    "Backend",
    "Capability",
    "ChannelKind",
    "Chunk",
    "Clock",
    "ControlKind",
    "ControlOp",
    "DatagramBackend",
    "Device",
    "DeviceInfo",
    "DeviceKey",
    "Echo",
    "EndpointBackend",
    "EthernetSettings",
    "Faults",
    "HidSettings",
    "ImmediateReplyBackend",
    "InterruptibleWriteBackend",
    "KeyTier",
    "LineStateBackend",
    "LineStates",
    "LoopbackBackend",
    "NetworkCapabilities",
    "NetworkError",
    "PartialWrite",
    "PeerBackend",
    "PeerWriteBackend",
    "PerfCounterClock",
    "Perfect",
    "Prop",
    "ReconnectGuard",
    "Register",
    "ReplyPeerBackend",
    "RequestError",
    "ScanResult",
    "Scheduler",
    "SerialCapabilities",
    "SerialSettings",
    "TcpServerStatus",
    "TcpSettings",
    "TlsFileCheck",
    "TlsInfoBackend",
    "TlsNegotiated",
    "TlsSettings",
    "UdpSettings",
    "UncertainWrite",
    "UsbLocation",
    "UsbSettings",
    "WireBackend",
    "WriteNotStarted",
    "match_usb_device",
    "network_capabilities_for",
    "serial_capability_reason",
    "tcp_capability_reason",
    "udp_capability_reason",
]
