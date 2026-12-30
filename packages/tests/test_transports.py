"""Check transport contracts and virtual devices without optional drivers."""

import math
import sys
import unittest
from dataclasses import replace

from protobench_core import ChannelKind
import protobench_transports as transports
from protobench_transports import (
    Backend,
    Chunk,
    ControlOp,
    Echo,
    Faults,
    LoopbackBackend,
    Scheduler,
)
from protobench_transports.simulator import CableUnplugged, Outage, ZeroRead


class FakeBackend:
    """Independent implementation with no inheritance or optional modem features."""

    def __init__(self) -> None:
        self.opened = False
        self.request = b""

    def open(self) -> None:
        self.opened = True

    def write(self, data: bytes, timeout_s: float) -> int:
        if not self.opened:
            raise transports.WriteNotStarted(cancelled=False)
        self.request = data
        return len(data)

    def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
        if not self.request:
            return None
        data, self.request = self.request[:max_bytes], self.request[max_bytes:]
        return Chunk(data, frame_complete=not self.request)

    def control(self, op: ControlOp) -> None:
        raise NotImplementedError

    def cancel(self) -> None:
        self.request = b""

    def close(self) -> None:
        self.cancel()
        self.opened = False


class TransportTests(unittest.TestCase):
    def test_external_backend_fits_the_minimum_protocol(self) -> None:
        backend: Backend = FakeBackend()
        self.assertNotIsInstance(backend, transports.LineStateBackend)
        with self.assertRaises(transports.WriteNotStarted) as refused:
            backend.write(b"closed", 0)
        self.assertFalse(refused.exception.cancelled)
        backend.open()
        self.addCleanup(backend.close)
        self.assertEqual(backend.write(b"abcd", 0), 4)
        self.assertEqual(backend.read(2, 0), Chunk(b"ab", frame_complete=False))
        backend.cancel()
        self.assertIsNone(backend.read(2, 0))

    def test_uncertain_write_is_a_permanent_network_error(self) -> None:
        error = transports.UncertainWrite("write.timeout", cancelled=True)
        self.assertIsInstance(error, transports.NetworkError)
        self.assertEqual(error.message_key, "write.timeout")
        self.assertTrue(error.cancelled)
        self.assertTrue(error.permanent)

    def test_close_and_reopen_drop_unread_bytes_and_cancellation(self) -> None:
        backend = LoopbackBackend(Echo(), Scheduler())
        with self.assertRaises(ConnectionError):
            backend.read(1, 0)
        backend.open()
        self.addCleanup(backend.close)
        backend.write(b"old", 0)
        self.assertEqual(backend.read(1, 0), Chunk(b"o", frame_complete=False))
        backend.cancel()
        with self.assertRaises(InterruptedError):
            backend.write(b"ignored", 0)
        backend.close()
        backend.close()
        with self.assertRaises(ConnectionError):
            backend.write(b"closed", 0)
        backend.open()
        self.assertIsNone(backend.read(1, 0))
        self.assertEqual(backend.write(b"new", 0), 3)
        self.assertEqual(backend.read(3, 0), Chunk(b"new"))

    def test_cancellation_interrupts_a_wait_at_the_scheduled_time(self) -> None:
        clock = Scheduler()
        backend = LoopbackBackend(Echo(), clock, Faults(late_ns=100))
        backend.open()
        self.addCleanup(backend.close)
        backend.write(b"pending", 0)
        clock.at(50, backend.cancel)
        with self.assertRaises(InterruptedError):
            backend.read(7, 1)
        self.assertEqual(clock.monotonic_ns(), 50)
        with self.assertRaises(InterruptedError):
            backend.read(7, 0)

    def test_read_limit_and_link_limit_preserve_boundaries_after_timeout(self) -> None:
        clock = Scheduler()
        backend = LoopbackBackend(Echo(), clock, Faults(late_ns=10, chunk_size=2, gap_ns=5))
        backend.open()
        self.addCleanup(backend.close)
        self.assertEqual(backend.write(b"\x00ABC", math.inf), 4)
        self.assertIsNone(backend.read(4, 9e-9))
        self.assertEqual(clock.monotonic_ns(), 9)
        self.assertEqual(backend.read(1, 1e-9), Chunk(b"\x00", frame_complete=False))
        self.assertIsNone(backend.read(4, 0))
        self.assertEqual(backend.read(4, 1), Chunk(b"AB", frame_complete=False))
        self.assertEqual(backend.read(4, 1), Chunk(b"C"))
        self.assertEqual(clock.monotonic_ns(), 20)
        self.assertIsNone(backend.read(4, 0))

    def test_empty_read_is_distinct_from_timeout(self) -> None:
        backend = LoopbackBackend(ZeroRead(idle_ns=1), Scheduler())
        backend.open()
        self.addCleanup(backend.close)
        self.assertIsNone(backend.read(1, 0))
        self.assertEqual(backend.read(1, 1), Chunk(b""))

    def test_invalid_arguments_do_not_consume_a_reply(self) -> None:
        backend = LoopbackBackend(Echo(), Scheduler())
        backend.open()
        self.addCleanup(backend.close)
        backend.write(b"queued", 0)
        for size in (-1, 0):
            with self.subTest(size=size), self.assertRaises(ValueError):
                backend.read(size, 0)
        for timeout in (-1.0, math.nan, math.inf):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                backend.read(1, timeout)
        with self.assertRaises(NotImplementedError):
            backend.control(ControlOp(transports.ControlKind.DTR))
        self.assertEqual(backend.read(9, 0), Chunk(b"queued"))

    def test_failed_open_remains_closed_and_link_outage_recovers(self) -> None:
        broken = LoopbackBackend(CableUnplugged(), Scheduler())
        with self.assertRaises(ConnectionError):
            broken.open()
        with self.assertRaises(ConnectionError):
            broken.write(b"x", 0)
        broken.close()

        clock = Scheduler()
        backend = LoopbackBackend(Echo(), clock, Faults(up_ns=5, down_ns=3))
        backend.open()
        self.addCleanup(backend.close)
        with self.assertRaises(Outage):
            backend.read(1, 1)
        self.assertEqual(clock.monotonic_ns(), 5)
        with self.assertRaises(Outage):
            backend.open()
        clock.advance_to(8)
        backend.open()
        self.assertEqual(backend.write(b"x", 0), 1)
        self.assertEqual(backend.read(1, 0), Chunk(b"x"))

    def test_settings_validate_without_drivers(self) -> None:
        self.assertIs(transports.ChannelKind, ChannelKind)
        self.assertEqual(transports.TcpSettings().tls, transports.TlsSettings())
        with self.assertRaises(ValueError):
            transports.SerialSettings(baudrate=0)
        with self.assertRaises(ValueError):
            transports.TcpSettings(port=65536)
        with self.assertRaises(ValueError):
            transports.UdpSettings(max_datagram=0)
        with self.assertRaises(ValueError):
            transports.EthernetSettings(vlan_id=0)
        with self.assertRaises(ValueError):
            transports.UsbSettings(endpoint_in=1)
        with self.assertRaises(ValueError):
            transports.HidSettings(report_length=0)

    def test_location_retains_serial_evidence_across_scans(self) -> None:
        location = transports.DeviceKey("location", "port-1")
        serial = transports.DeviceKey("serial", "unit-A")
        prop = transports.Prop("device", "serial_number", "unit-A", "test")
        info = transports.DeviceInfo(
            ChannelKind.USB, (serial, location), "usb", "1", properties=(prop,)
        )
        selected = transports.UsbLocation.for_device(info, location)
        if selected is None:
            self.fail("USB location was not accepted")
        scan = replace(info, keys=(location,), open_target="2", properties=())
        self.assertEqual(selected.observe(scan), replace(scan, properties=(prop,)))
        snapshot = replace(info, open_target="2")
        self.assertEqual(selected.info, snapshot)
        conflict = replace(scan, properties=(replace(prop, value="unit-B"),))
        self.assertIsNone(selected.observe(conflict))
        self.assertEqual(selected.info, snapshot)

    def test_no_desktop_or_optional_driver_loads(self) -> None:
        forbidden = {"protobench", "PySide6", "shiboken6", "pyqtgraph", "serial", "usb", "hid"}
        self.assertEqual(forbidden.intersection(sys.modules), set())


if __name__ == "__main__":
    unittest.main()
