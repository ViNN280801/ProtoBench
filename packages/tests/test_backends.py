"""Exercise standalone adapters with synthetic drivers and no application imports."""

import socket
import sys
import unittest
from unittest.mock import Mock, patch

from protobench_core import ChannelKind
from protobench_transports.backends.ethernet import EthernetBackend
from protobench_transports.backends.serial import CapabilityError, PySerialBackend
from protobench_transports.backends.tcp import TcpClientBackend, TcpServerBackend
from protobench_transports.backends.udp import UdpBackend
from protobench_transports.backends.usb import HidBackend, UsbBackend, UsbError, bundled_libusb
from protobench_transports.devices import DeviceInfo, Prop, ScanResult, network_keys, usb_keys
from protobench_transports.ethernet_settings import EthernetSettings
from protobench_transports.network import RequestError, TcpSettings, UdpSettings
from protobench_transports.serial_settings import SerialSettings
from protobench_transports.transport import Chunk
from protobench_transports.usb_settings import HidSettings, UsbSettings


def usb_device(kind: ChannelKind) -> DeviceInfo:
    return DeviceInfo(
        kind,
        usb_keys(1, 2, path="test"),
        "test",
        "test",
        properties=(
            Prop("identity", "vid", "0001", "test"),
            Prop("identity", "pid", "0002", "test"),
        ),
    )


class BackendTests(unittest.TestCase):
    def test_imports_do_not_need_the_gui_or_the_drivers(self) -> None:
        forbidden = {
            "protobench",
            "protobench_frames",
            "PySide6",
            "shiboken6",
            "pyqtgraph",
            "serial",
            "usb",
            "libusb_package",
            "hid",
            "psutil",
        }
        self.assertEqual(forbidden.intersection(sys.modules), set())

    def test_serial_loads_at_open_and_closes_once(self) -> None:
        backend = PySerialBackend(SerialSettings(port="fixture"), platform="linux")
        driver = Mock()
        port = driver.serial_for_url.return_value
        port.write.side_effect = [1, 2]
        port.read.return_value = b"ok"
        with patch.dict(sys.modules, serial=driver):
            backend.open()
        driver.serial_for_url.assert_called_once_with("fixture", do_not_open=True)
        port.open.assert_called_once_with()
        self.assertEqual(backend.write(b"abc", 1), 3)
        self.assertEqual(backend.read(8, 0.1), Chunk(b"ok"))
        backend.cancel()
        port.cancel_read.assert_called_once_with()
        port.cancel_write.assert_called_once_with()
        backend.close()
        backend.close()
        port.close.assert_called_once_with()

    def test_serial_validation_precedes_driver_lookup(self) -> None:
        with patch.dict(sys.modules, serial=None):
            with self.assertRaises(CapabilityError) as invalid:
                PySerialBackend(SerialSettings(), platform="linux").open()
            self.assertEqual(invalid.exception.message_key, "serial.error.port_required")
            with self.assertRaises(ModuleNotFoundError):
                PySerialBackend(SerialSettings(port="fixture"), platform="linux").open()

    def test_tcp_client_cancellation_and_server_role(self) -> None:
        settings = TcpSettings()
        sock = Mock()
        sock.connect_ex.return_value = 0
        sock.recv.return_value = b"ok"
        backend = TcpClientBackend(
            settings, platform="linux", socket_factory=Mock(return_value=sock)
        )
        entry = (socket.AF_INET, socket.SOCK_STREAM, 0, "", (settings.host, settings.port))
        with patch("socket.getaddrinfo", return_value=[entry]):
            backend.open()
        self.assertEqual(backend.read(2, 1), Chunk(b"ok"))
        backend.cancel()
        sock.shutdown.assert_called_once_with(socket.SHUT_RDWR)
        self.assertIsNone(backend.read(2, 1))
        sock.recv.assert_called_once_with(2)
        backend.close()
        sock.close.assert_called_once_with()
        with self.assertRaises(ValueError):
            TcpServerBackend(settings, platform="linux")

    def test_udp_rejects_an_early_reply_then_keeps_the_sender(self) -> None:
        sock = Mock()
        peer = ("127.0.0.1", 3210)
        sock.recvfrom.return_value = (b"one", peer)
        sock.sendto.return_value = 3
        backend = UdpBackend(
            UdpSettings(reply_to_last_sender=True),
            platform="linux",
            socket_factory=Mock(return_value=sock),
        )
        backend.open()
        with self.assertRaises(RequestError) as missing:
            backend.write(b"two", 1)
        self.assertEqual(missing.exception.message_key, "network.error.no_sender")
        self.assertEqual(backend.read(16, 0), Chunk(b"one", True, "127.0.0.1:3210"))
        self.assertEqual(backend.write(b"two", 1), 3)
        sock.sendto.assert_called_once_with(b"two", peer)
        backend.close()
        sock.close.assert_called_once_with()

    def test_missing_usb_library_releases_the_target(self) -> None:
        info = usb_device(ChannelKind.USB)
        scan = Mock(return_value=ScanResult(info.kind, (info,)))
        package = Mock()
        package.get_library_path.return_value = None
        for _ in range(2):
            backend = UsbBackend(UsbSettings(), info, scan, "linux")
            with patch.dict(sys.modules, usb=Mock(), libusb_package=package):
                with self.assertRaises(UsbError) as missing:
                    backend.open()
            self.assertEqual(missing.exception.message_key, "usb.error.library")
            self.assertTrue(missing.exception.permanent)
        package.get_libusb1_backend.assert_not_called()

    def test_bundled_library_requires_a_backend(self) -> None:
        package = Mock()
        package.get_libusb1_backend.return_value = None
        load = Mock(return_value=package)
        with self.assertRaises(ImportError):
            bundled_libusb(load)
        package.get_libusb1_backend.return_value = object()
        self.assertIs(bundled_libusb(load), package.get_libusb1_backend.return_value)

    def test_hid_loads_on_open_and_keeps_the_report_boundary(self) -> None:
        info = usb_device(ChannelKind.HID)
        backend = HidBackend(
            HidSettings(report_id=4), info, lambda: ScanResult(info.kind, (info,)), "win32"
        )
        hid = Mock()
        dev = hid.device.return_value
        dev.read.return_value = b"\x04ok"
        with patch.dict(sys.modules, hid=hid):
            backend.open()
        self.addCleanup(backend.close)
        dev.open_path.assert_called_once_with(b"test")
        self.assertEqual(backend.read(2, 0.1), Chunk(b"ok"))
        backend.close()
        dev.close.assert_called_once_with()

    def test_ethernet_uses_the_injected_driver_for_the_selected_interface(self) -> None:
        mac = "00:10:20:30:40:50"
        info = DeviceInfo(
            ChannelKind.ETHERNET,
            network_keys(mac, "test"),
            "test",
            "test",
            properties=(Prop("identity", "mac", mac, "test"),),
        )
        factory = Mock()
        backend = EthernetBackend(
            EthernetSettings(destination="02:00:00:00:00:01"),
            info,
            info.keys[0],
            lambda: ScanResult(info.kind, (info,)),
            "linux",
            factory,
        )
        backend.open()
        self.addCleanup(backend.close)
        factory.assert_called_once_with("linux", info, False)
        backend.close()
        factory.return_value.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
