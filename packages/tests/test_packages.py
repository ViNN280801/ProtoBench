"""Exercise the public APIs with a synthetic echo protocol."""

import sys
import unittest

import protobench_core as core
import protobench_frames as frames

# Greg Cook, Catalogue of parametrised CRC algorithms, CRC-16/MODBUS
# https://reveng.sourceforge.io/crc-catalogue/16.htm#crc.cat.crc-16-modbus
# The low byte comes first in this example.
WIRE = b"123456789\x37\x4b"
LAYOUT = (
    frames.Code("command"),
    frames.Const("body", b"23456789"),
    frames.Checksum(
        "crc", frames.SpanRange("command", "body"), "CRC-16/MODBUS", byte_order="little"
    ),
)
ECHO = frames.Protocol(
    blocks=LAYOUT,
    commands=(frames.Command("echo", b"1", response=LAYOUT),),
    settings=frames.Settings(receive=frames.Receive("fixed", size=len(WIRE))),
)


def reader() -> frames.Deframer:
    command = frames.resolve_command(ECHO, "echo", channel=core.ChannelKind.SERIAL)
    return frames.Deframer(frames.ReceivePlan.for_command(command))


class PackageTests(unittest.TestCase):
    def test_shared_types(self) -> None:
        self.assertIs(frames.ChannelKind, core.ChannelKind)
        self.assertIs(frames.Issue, core.Issue)
        self.assertIs(frames.Level, core.Level)
        self.assertIs(frames.issue, core.issue)

    def test_crc_check_value_and_wire_order(self) -> None:
        crc = frames.algorithm("CRC-16/MODBUS")
        if isinstance(crc, frames.Rejected):
            self.fail(str(crc))
        self.assertEqual(crc.compute(b"123456789"), 0x4B37)
        built = frames.resolve_and_build(ECHO, "echo", channel=core.ChannelKind.SERIAL)
        self.assertFalse(built.issues)
        self.assertEqual(built.wire, WIRE)
        self.assertEqual(built.logical, WIRE)

    def test_unknown_command_returns_issues_only(self) -> None:
        built = frames.resolve_and_build(ECHO, "missing")
        self.assertFalse(built.wire)
        self.assertIsInstance(built.issues[0], core.Issue)

    def test_every_single_cut_and_next_frame(self) -> None:
        for cut in range(1, len(WIRE)):
            with self.subTest(cut=cut):
                stream = reader()
                self.assertEqual(stream.feed(WIRE[:cut], 1), [])
                self.assertEqual(stream.poll(2), [])
                decoded = stream.feed(WIRE[cut:] + WIRE, 3)
                self.assertEqual([item.wire for item in decoded], [WIRE, WIRE])
                for item in decoded:
                    self.assertIsNone(item.problem)
                    self.assertTrue(item.matches)
                self.assertEqual(stream.finish(4), [])
                self.assertEqual(stream.errors, 0)

    def test_response_factory_decodes_a_split_echo(self) -> None:
        command = frames.resolve_command(ECHO, "echo")
        stream = frames.ResponsePlan.for_command(command).create_framer()
        self.assertIsInstance(stream, frames.ResponseFramer)
        self.assertEqual(stream.feed(WIRE[:1], 10), [])
        (packet,) = stream.feed(WIRE[1:], 20)
        self.assertIsNone(packet.problem)
        self.assertTrue(packet.matches)
        self.assertEqual(packet.command_id, "echo")
        self.assertEqual(packet.wire, WIRE)
        self.assertEqual(stream.finish(30), [])

    def test_failed_crc_does_not_poison_next_frame(self) -> None:
        stream = reader()
        damaged = WIRE[:-1] + b"\x00"
        bad, good = stream.feed(damaged + WIRE, 1)
        if not isinstance(bad.problem, core.Issue):
            self.fail("The corrupted frame did not produce a validation issue")
        self.assertEqual(bad.problem.code, "receive.error.checksum")
        self.assertFalse(bad.matches)
        self.assertTrue(good.matches)
        self.assertEqual(good.wire, WIRE)
        self.assertEqual(stream.errors, 1)

    def test_truncated_frame_is_reported_once(self) -> None:
        stream = reader()
        self.assertEqual(stream.feed(WIRE[:-1], 1), [])
        (partial,) = stream.finish(2)
        self.assertEqual(partial.wire, WIRE[:-1])
        if not isinstance(partial.problem, core.Issue):
            self.fail("The truncated frame did not produce a validation issue")
        self.assertEqual(partial.problem.code, "receive.error.incomplete")
        self.assertFalse(partial.matches)
        self.assertEqual(stream.finish(3), [])
        self.assertEqual(stream.errors, 1)

    def test_poll_at_idle_deadline(self) -> None:
        settings = frames.Settings(receive=frames.Receive("idle", gap_ms=1))
        stream = frames.Deframer(frames.ReceivePlan(settings))
        self.assertEqual(stream.feed(b"data", 0), [])
        self.assertEqual(stream.poll(999_999), [])
        (packet,) = stream.poll(1_000_000)
        self.assertEqual((packet.wire, packet.t_ns), (b"data", 1_000_000))
        self.assertEqual(stream.poll(2_000_000), [])
        self.assertEqual(stream.finish(2_000_000), [])

    def test_no_desktop_or_driver_imports(self) -> None:
        forbidden = {"protobench", "PySide6", "shiboken6", "pyqtgraph", "serial", "usb", "hid"}
        self.assertEqual(forbidden.intersection(sys.modules), set())


if __name__ == "__main__":
    unittest.main()
