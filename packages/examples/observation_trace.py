"""Write and reopen a synthetic measurement with its original bytes and unit."""

from pathlib import Path
from tempfile import TemporaryDirectory

from protobench_frames import BlockValue
from protobench_observation import ChannelKind, Record, Source, Trace, export_trace, read_trace


def main() -> None:
    source = Source("sample", "Voltmeter")
    raw = b"\x00\xff"
    millivolts = int.from_bytes(raw, "big")
    field = BlockValue("voltage", "read.voltage", "u16", 0, 2, millivolts, raw, "mV", True)
    row = Record(
        source.session,
        seq=1,
        mono_ns=500,
        wall_ns=1_720_000_123_456_789_123,
        channel=ChannelKind.USB,
        direction="rx",
        raw=raw,
        command_id="read",
        decoded=(field,),
    )
    with TemporaryDirectory() as folder:
        path = Path(folder) / "sample.pbtrace"
        export_trace(path, Trace(source, (row,)))
        trace = read_trace(path)

    for record in trace.records:
        for reading in record.decoded:
            print(trace.source.name, record.raw.hex(" "), reading.value, reading.unit)


if __name__ == "__main__":
    main()
