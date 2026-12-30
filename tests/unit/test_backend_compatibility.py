"""The desktop and independent consumers must use the same adapters and reservations."""

from importlib import import_module

import pytest

from protobench.domain.devices import ChannelKind, DeviceInfo, ScanResult, usb_keys
from protobench.infrastructure.transports import native
from protobench_transports.backends import native as library_native


_EXPORTS = {
    "serial.backend": "CapabilityError RS485Mode PySerialPort PySerialModule PySerialBackend",
    "tcp.backend": "TcpClientBackend TcpServerBackend",
    "tcp.tls": (
        "MINIMUM_VERSION new_client_context new_server_context check_tls_files client_handshake "
        "server_handshake negotiated close_tls_quietly"
    ),
    "tcp.tls_files": "MAX_PEM_BYTES read_pem_bytes private_snapshot",
    "udp.backend": "UdpBackend",
    "usb": "UsbBackend HidBackend UsbError",
    "usb.base": "UsbError PartialUsbWrite timeout_ms timed_out DeviceBackend",
    "usb.generic": "UsbBackend",
    "usb.hid": "HidBackend",
    "usb.hidraw": "Hidraw",
    "ethernet": "EthernetError RollbackError rollback Driver EthernetBackend",
    "ethernet.linux": "Packet",
    "ethernet.pcap": "Pcap",
    "native": "TargetLease same_usb_serial claim_target run_native",
    "network_options": (
        "SELECT_SLICE_S apply_address_reuse apply_buffers apply_tcp_connection_options "
        "any_address mapped_os_error close_quietly"
    ),
}


@pytest.mark.parametrize("module", _EXPORTS)
def test_desktop_imports_retain_backend_objects(module: str) -> None:
    desktop = import_module(f"protobench.infrastructure.transports.{module}")
    library = import_module(f"protobench_transports.backends.{module}")
    for name in _EXPORTS[module].split():
        assert getattr(desktop, name) is getattr(library, name), name


@pytest.mark.parametrize(
    ("module", "backend", "exports"),
    [
        ("network", "network_snapshot", "AddrInfo StatsInfo NetSnapshot"),
        ("windows_network", "windows_network", "npcap_path adapter_guid"),
    ],
)
def test_discovery_shares_network_types(module: str, backend: str, exports: str) -> None:
    desktop = import_module(f"protobench.infrastructure.discovery.{module}")
    library = import_module(f"protobench_transports.backends.{backend}")
    for name in exports.split():
        assert getattr(desktop, name) is getattr(library, name), name


def test_native_target_cannot_be_claimed_twice_across_import_paths() -> None:
    info = DeviceInfo(ChannelKind.HID, usb_keys(1, 2, path="test"), "test", "test")
    scan = ScanResult(info.kind, (info,))
    lease = native.claim_target(info, scan)
    assert lease is not None
    try:
        assert library_native.claim_target(info, scan) is None
    finally:
        lease.release()
    replacement = library_native.claim_target(info, scan)
    assert replacement is not None
    replacement.release()
