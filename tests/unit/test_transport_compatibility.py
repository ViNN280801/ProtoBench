"""Legacy desktop imports and the transport package must share the same objects."""

from importlib import import_module

import pytest

import protobench_core as core
import protobench_transports as transports
from protobench.application.transport import ports
from protobench.domain import devices, simulator, transport
from protobench.infrastructure.transports import loopback


def test_desktop_and_standalone_share_channel_and_backend_contracts() -> None:
    assert devices.ChannelKind is transports.ChannelKind is core.ChannelKind
    assert ports.Backend is transports.Backend
    assert ports.Clock is transports.Clock
    assert simulator.Echo is transports.Echo
    assert simulator.Scheduler is transports.Scheduler
    assert simulator.Faults is transports.Faults
    assert loopback.LoopbackBackend is transports.LoopbackBackend


def test_desktop_can_use_the_library_with_its_original_value_types() -> None:
    backend: ports.Backend = loopback.LoopbackBackend(transports.Echo(), simulator.Scheduler())
    backend.open()
    try:
        assert backend.write(b"abc", 0) == 3
        assert backend.read(2, 0) == transport.Chunk(b"ab", frame_complete=False)
        assert backend.read(2, 0) == transports.Chunk(b"c")
    finally:
        backend.close()


# Original names at the desktop boundary, independent of the new public exports.
_EXPORTS = {
    "domain.devices": (
        "devices",
        "ChannelKind KIND_ORDER KeyTier TIER_ORDER MAX_VALUE clean_text DeviceKey Prop "
        "DeviceInfo ScanResult usable_serial usb_keys normalise_mac is_global_mac "
        "network_keys endpoint_key",
    ),
    "domain.capabilities": ("capabilities", "Capability"),
    "domain.network": (
        "network",
        "TCP_ROLES TCP_SEND_TARGETS TLS_VERIFY_MODES TLS_CA_SOURCES TLS_CLIENT_AUTH "
        "DEFAULT_TCP_PORT DEFAULT_CONNECT_TIMEOUT_MS DEFAULT_BACKLOG DEFAULT_MAX_CLIENTS "
        "DEFAULT_CLIENT_BUFFER DEFAULT_KEEPALIVE_IDLE_S DEFAULT_KEEPALIVE_INTERVAL_S "
        "DEFAULT_KEEPALIVE_COUNT DEFAULT_MULTICAST_TTL DEFAULT_MAX_DATAGRAM MIN_PORT MAX_PORT "
        "MAX_HOST_LENGTH MAX_PATH_LENGTH MAX_TIMEOUT_MS MAX_BACKLOG MAX_CLIENTS MAX_BUFFER "
        "MAX_DATAGRAM MAX_MULTICAST_GROUPS MAX_MULTICAST_TTL MAX_KEEPALIVE_S "
        "MAX_KEEPALIVE_COUNT MAX_LINGER_S MAX_PEER_LENGTH NetworkError RequestError "
        "check_host check_path check_peer_text format_peer check_multicast_groups "
        "check_multicast_interface TlsSettings TcpSettings UdpSettings TlsNegotiated "
        "tls_identity tls_settings_error tcp_settings_error udp_settings_error",
    ),
    "domain.network_capabilities": (
        "network_capabilities",
        "NetworkCapabilities network_capabilities_for tcp_capability_reason udp_capability_reason",
    ),
    "domain.serial": (
        "serial_settings",
        "PARITIES STOP_BITS FLOW_CONTROLS MAX_BAUDRATE MAX_TIMEOUT_MS MAX_BUFFER_SIZE "
        "SerialSettings",
    ),
    "domain.serial_capabilities": (
        "serial_capabilities",
        "SerialCapabilities capabilities_for serial_capability_reason",
    ),
    "domain.ethernet": (
        "ethernet_settings",
        "LIMITS TEXT MAX_FRAME unicast EthernetSettings interface_error encode_frame decode_frame",
    ),
    "domain.usb": (
        "usb_settings",
        "match_usb_device TRANSFER_TYPES REPORT_TYPES USB_LIMITS HID_LIMITS "
        "UsbSettings HidSettings",
    ),
    "domain.transport": ("transport", "Chunk LineStates ControlKind ControlOp"),
    "application.transport.ports": (
        "ports",
        "TlsFileCheck Clock Backend EndpointBackend DatagramBackend ImmediateReplyBackend "
        "ReconnectGuard PartialWrite WriteNotStarted UncertainWrite InterruptibleWriteBackend "
        "WireBackend ReplyPeerBackend PeerWriteBackend TcpServerStatus LineStateBackend "
        "PeerBackend TlsInfoBackend",
    ),
    "application.transport.channel_state": ("location", "UsbLocation"),
    "infrastructure.transports.clock": ("clock", "PerfCounterClock"),
    "infrastructure.transports.loopback": ("loopback", "LoopbackBackend"),
    "domain.simulator.device": (
        "simulator.device",
        "MAX_IO MAX_FRAMES payload Outage Device Perfect Echo Register Faults Link",
    ),
    "domain.simulator.behaviors": (
        "simulator.behaviors",
        "Silent FrozenDevice PartialThenFrozen Fragmented SlowTrickle ZeroRead CorruptedCrc "
        "CableUnplugged Disconnecting WorksThenDisconnects Intermittent",
    ),
    "domain.simulator.scheduler": ("simulator.scheduler", "MAX_EVENTS natural Scheduler"),
}


@pytest.mark.parametrize("module", _EXPORTS)
def test_legacy_imports_retain_public_objects(module: str) -> None:
    new_module, exports = _EXPORTS[module]
    desktop = import_module(f"protobench.{module}")
    library = import_module(f"protobench_transports.{new_module}")
    for name in exports.split():
        assert getattr(desktop, name) is getattr(library, name), name
