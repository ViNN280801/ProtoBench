"""Portable files from synthetic measurements, without application fixtures."""

import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from protobench_core import ChannelKind
from protobench_frames import BlockValue
from protobench_observation.capture import Writer, serialize
from protobench_observation.exchange import Capture, FrameDecode, Record
from protobench_observation.observation import Source, Trace
from protobench_observation.observation_pcap import read_pcap
from protobench_observation.traces import TraceWriter, export_trace, read_trace

SOURCE = Source("meter", "Bench meter", model="V1", serial="0023", protocol="example")
ROW = Record(
    "meter",
    17,
    500,
    1_720_000_123_456_789_123,
    ChannelKind.USB,
    "rx",
    b"\x00\xff",
    peer="sensor",
    local="bench",
    tx_ref=12,
)
FIELD = BlockValue("signal", "read.signal", "u16", 0, 2, 255, ROW.raw, "mV", True)


class TraceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(self.enterContext(TemporaryDirectory()))

    def test_reads_a_fixed_v1_measurement_without_using_the_current_writer(self) -> None:
        path = self.folder / "v1.pbtrace"
        path.write_bytes(
            b'b281a9da {"format":"pbtrace","version":1,"id":"0123456789abcdef0123456789abcdef",'
            b'"part":1,"source":{"session":"meter","name":"Bench meter","manufacturer":"",'
            b'"model":"V1","vid":"","pid":"","serial":"0023","address":"","protocol":"example",'
            b'"origin":"","coverage":""},"filtered":false}\n'
            b'4476d9b6 {"seq":17,"mono_ns":500,"wall_ns":1720000123456789123,"channel":"usb",'
            b'"direction":"rx","hex":"00ff","length":2,"peer":"sensor","local":"bench",'
            b'"tx_ref":12,"event":"","args":[],"error":false,"tls":false,"elapsed":0,"delta":0,'
            b'"command_id":null,"unsolicited":false,"problem":"","decoded":[["signal",'
            b'"read.signal","u16",0,2,255,"00ff","mV",true]],"frames":[]}\n'
            b'5b6e7b29 {"count":1,"incomplete":false,"lost":0,"next":false}\n'
        )
        self.assertEqual(read_trace(path), Trace(SOURCE, (replace(ROW, decoded=(FIELD,)),)))

    def test_export_preserves_order_duplicates_and_measurement_metadata(self) -> None:
        row = replace(
            ROW,
            tls=True,
            elapsed=125,
            delta=-3,
            command_id="measure",
            decoded=(FIELD,),
            frames=(FrameDecode("measure", False, (FIELD,), tx_id=12),),
        )
        event = replace(
            ROW,
            seq=18,
            raw=b"",
            direction="event",
            event="fault",
            args=(("line", "1"), ("line", "2")),
            error=True,
        )
        trace = Trace(SOURCE, (row, row, event), incomplete=True, filtered=True, lost=3)
        path = self.folder / "readings.pbtrace"
        export_trace(path, trace)
        self.assertEqual(read_trace(path), trace)
        with self.assertRaises(FileExistsError):
            export_trace(path, Trace(SOURCE, ()))
        self.assertEqual(read_trace(path), trace)

    def test_writer_attaches_late_decoding_without_a_second_sample(self) -> None:
        path = self.folder / "delayed.pbtrace"
        writer = TraceWriter(path, SOURCE)
        updated = replace(ROW, command_id="measure", decoded=(FIELD,))
        writer.offer(ROW)
        writer.annotate(updated)
        writer.stop()
        self.assertTrue(writer.wait(3))
        self.assertEqual((writer.progress.state, writer.progress.confirmed), ("done", 1))
        self.assertEqual(read_trace(path), Trace(SOURCE, (updated,)))

    def test_interruption_recovers_only_complete_rows_and_corruption_is_rejected(self) -> None:
        path = self.folder / "partial.pbtrace"
        export_trace(path, Trace(SOURCE, (ROW, ROW)))
        blob = path.read_bytes()
        header, first, second, _ = blob.splitlines(keepends=True)
        path.write_bytes(header + first + second[:12])
        self.assertEqual(read_trace(path), Trace(SOURCE, (ROW,), incomplete=True))
        path.write_bytes(blob.replace(b'"00ff"', b'"ff00"', 1))
        with self.assertRaises(ValueError):
            read_trace(path)

    def test_exchange_jsonl_preserves_the_original_layout_and_has_no_seal(self) -> None:
        path = self.folder / "old.jsonl"
        legacy = (
            b'{"session": "meter", "seq": 17, "wall_ns": 1720000123456789123, "mono_ns": 500, '
            b'"channel": "usb", "direction": "rx", "kind": "chunk", "local": "bench", '
            b'"peer": "sensor", "tx_ref": 12, "event": "", "args": {}, "error": false, '
            b'"tls": false, "hex": "00ff", "values": {}}\n'
        )
        self.assertEqual(serialize(ROW, "jsonl"), legacy)
        path.write_bytes(legacy)
        self.assertEqual(read_trace(path), Trace(Source("meter", "meter"), (ROW,), incomplete=True))
        for value in (b"true", b"-1", b"1.2", b'"17"'):
            with self.subTest(value=value):
                path.write_bytes(legacy.replace(b'"seq": 17,', b'"seq": ' + value + b","))
                with self.assertRaises(ValueError):
                    read_trace(path)

    def test_offline_packet_file_uses_utc_microseconds_and_keeps_direction(self) -> None:
        rx = replace(ROW, channel=ChannelKind.TCP_CLIENT, tls=True)
        tx = replace(rx, direction="tx", seq=18, wall_ns=rx.wall_ns + 2_300, raw=b"\x80")
        options = Capture(str(self.folder), "meter", "pcapng", tls=True, snapshot=(rx, tx))
        writer = Writer(options)
        self.assertTrue(writer.wait(3))
        self.assertEqual(writer.progress.state, "done")
        (path,) = self.folder.glob("*.pcapng")
        trace = read_pcap(path)
        self.assertEqual(trace.source.origin, "pcapng")
        for original, saved in zip((rx, tx), trace.records, strict=True):
            wall = original.wall_ns // 1000 * 1000
            self.assertEqual(saved.wall_ns, wall)
            self.assertEqual(saved.direction, original.direction)
            self.assertEqual(saved.raw, original.raw)
            self.assertTrue(saved.tls)
        self.assertEqual(trace.records[1].delta, 2000)
        with self.assertRaises(ValueError):
            read_pcap(path, lambda: True)

    def test_failed_callback_cannot_confirm_a_written_record(self) -> None:
        def missing(key: str, /, **args: str) -> str:
            raise KeyError(key)

        event = replace(ROW, raw=b"", direction="event", event="fault")
        writer = Writer(Capture(str(self.folder), "meter", "txt", snapshot=(event,)), missing)
        self.assertTrue(writer.wait(3))
        self.assertEqual((writer.progress.state, writer.progress.confirmed), ("invalid", 0))

    def test_text_translation_is_optional_and_one_event_stays_on_one_line(self) -> None:
        row = replace(
            ROW, raw=b"", direction="event", event="fault", args=(("reason", "low\r\nsignal"),)
        )

        def translate(key: str, /, **args: str) -> str:
            return f"{key.upper()} ({args['reason']})"

        default = serialize(row, "txt")
        self.assertTrue(default.endswith(b"fault reason=low\\r\\nsignal\n"))
        translated = serialize(row, "txt", translator=translate)
        self.assertTrue(translated.endswith(b"FAULT (low\\r\\nsignal)\n"))
        self.assertEqual(len(translated.splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
