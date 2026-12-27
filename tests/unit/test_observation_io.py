"""Read-only trace import, bounded recording and explicit subset exports."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from threading import Event
from zlib import crc32

import pytest
from support import needs_symlinks

from protobench.application.exchange import FrameDecode, Record
from protobench.application.observation import Source, Trace
from protobench.domain.devices import ChannelKind
from protobench.domain.receive import BlockValue
from protobench.infrastructure import observation as io
from protobench.infrastructure.capture import serialize

SOURCE = Source("s1", "Thermomètre", "Meter Co.", "X", "0403", "6001", "s", "COM4", "Lab", "usb")
ROW = Record("s1", 35, 20, 1_800_000_000_123_456_789, ChannelKind.USB, "rx", b"\xff\x00")


def test_filtered_dump_roundtrips_metadata_raw_repeats_and_decodes(tmp_path: Path) -> None:
    values = (
        BlockValue("volts", "a.v", "f32", 0, 4, 1.5, b"\x00\x00\xc0?", "V", True),
        BlockValue("data", "a.b", "bytes", 4, 6, b"\x00\xff", b"\x00\xff"),
    )
    frame = FrameDecode("read", True, values, "bad.checksum", 2)
    decoded = replace(
        ROW,
        raw=b"\x00\x00\xc0?\x00\xff",
        tx_ref=2,
        tls=True,
        peer="board",
        local="pc",
        elapsed=15,
        delta=-3,
        command_id="read",
        decoded=values,
        frames=(frame,),
        unsolicited=True,
        problem="invalid",
        error=True,
    )
    event = replace(ROW, direction="event", event="err", args=(("a", "x"), ("a", "y")), raw=b"")
    trace = Trace(SOURCE, (decoded, decoded, event), True, True, 4)
    path = tmp_path / "subset.pbtrace"
    io.export_trace(path, trace)
    assert io.read_trace(path) == trace
    with pytest.raises(FileExistsError):
        io.export_trace(path, trace)
    assert io.read_trace(path) == trace
    writer = io.TraceWriter(path, SOURCE)
    assert writer.wait(3) and writer.progress.state == "io_error"
    assert io.read_trace(path) == trace


def test_recovery_requires_complete_rows_and_a_seal(tmp_path: Path) -> None:
    path = tmp_path / "capture.pbtrace"
    io.export_trace(path, Trace(SOURCE, (ROW, ROW)))
    original = path.read_bytes()
    lines = original.splitlines(keepends=True)
    for suffix in (b"", lines[2][:23]):
        path.write_bytes(b"".join(lines[:2]) + suffix)
        assert io.read_trace(path) == Trace(SOURCE, (ROW,), incomplete=True)
    for broken in (
        b"",
        b"unknown\n",
        original + b"extra",
        original.replace(b"ff00", b"ff01", 1),
        lines[0] + lines[2] + lines[-1],
    ):
        path.write_bytes(broken)
        with pytest.raises(ValueError):
            io.read_trace(path)
    path.write_bytes(original)
    with pytest.raises(ValueError):
        io.read_trace(path, lambda: True)


def test_late_decoding_preserves_offers_order_raw_bytes_and_counters(tmp_path: Path) -> None:
    path = tmp_path / "decoded.pbtrace"
    field = BlockValue("answer", "v", "u16", 0, 2, 255, ROW.raw)
    frame = FrameDecode("read", True, (field,), "crc", 2)
    updated = replace(
        ROW, command_id="read", unsolicited=True, decoded=(field,), frames=(frame,), problem="crc"
    )
    later = replace(ROW, seq=50, direction="tx")
    writer = io.TraceWriter(path, SOURCE)
    writer.annotate(updated)
    writer.offer(ROW)
    writer.offer(ROW)
    writer.offer(later)
    writer.annotate(replace(updated, session="other"))
    writer.annotate(replace(updated, seq=34))
    writer.annotate(replace(updated, command_id="initial"))
    writer.annotate(updated)
    writer.stop()
    writer.annotate(replace(updated, command_id="late"))
    assert writer.wait(2)
    assert writer.progress.state == "done" and writer.progress.confirmed == 3
    assert writer.lost == 0
    assert io.read_trace(path) == Trace(SOURCE, (ROW, updated, later))
    assert len(path.read_bytes().splitlines()) == 7


def test_annotation_cannot_change_wire_data(tmp_path: Path) -> None:
    path = tmp_path / "raw.pbtrace"
    writer = io.TraceWriter(path, SOURCE)
    writer.offer(ROW)
    writer.annotate(replace(ROW, raw=b"wrong bytes", command_id="spoof"))
    writer.stop()
    assert writer.wait(2)
    with pytest.raises(ValueError):
        io.read_trace(path)


def test_annotation_in_later_segment_and_oversized_update(tmp_path: Path) -> None:
    path = tmp_path / "continued.pbtrace"
    row = replace(ROW, raw=b"x" * 600)
    update = replace(row, command_id="delayed" * 80)
    writer = io.TraceWriter(path, SOURCE, segment_bytes=2200)
    writer.offer(row)
    writer.annotate(update)
    writer.offer(replace(ROW, seq=36))
    writer.stop()
    assert writer.wait(2) and writer.progress.confirmed == 2
    assert writer.progress.segment == 2 and writer.progress.state == "done"
    assert io.read_trace(path).records == (update, replace(ROW, seq=36))
    part = io.read_trace(tmp_path / "continued.002.pbtrace")
    assert part.incomplete and part.records == (replace(ROW, seq=36),)
    bounded = tmp_path / "bounded.pbtrace"
    writer = io.TraceWriter(bounded, SOURCE, queue_bytes=row.memory_cost)
    writer.offer(row)
    writer.annotate(update)
    assert writer.wait(2) and writer.progress.state == "overflow"
    assert writer.progress.confirmed == 1 and writer.lost == 0
    assert io.read_trace(bounded) == Trace(SOURCE, (row,), incomplete=True)


def test_writer_rotates_sealed_segments_without_replacing_files(tmp_path: Path) -> None:
    rows = tuple(replace(ROW, seq=i, raw=b"x" * 600) for i in range(1, 4))
    path = tmp_path / "full.pbtrace"
    writer = io.TraceWriter(path, SOURCE, segment_bytes=2200, segments=3)
    for row in rows:
        writer.offer(row)
    writer.stop()
    writer.stop()
    assert writer.wait(3) and writer.progress.state == "done"
    assert writer.progress.segment == writer.progress.confirmed == 3
    assert writer.lost == 0 and io.read_trace(path) == Trace(SOURCE, rows)
    assert all(f.stat().st_size <= 2200 for f in tmp_path.iterdir())
    middle = tmp_path / "full.002.pbtrace"
    assert io.read_trace(middle).incomplete
    middle.unlink()
    assert io.read_trace(path) == Trace(SOURCE, rows[:1], incomplete=True)
    middle.write_bytes(b"private")
    competing = tmp_path / "other.pbtrace"
    sibling = tmp_path / "other.002.pbtrace"
    sibling.write_bytes(b"private")
    writer = io.TraceWriter(competing, SOURCE, segment_bytes=2200)
    for row in rows:
        writer.offer(row)
    assert writer.wait(3) and writer.progress.state == "io_error"
    assert sibling.read_bytes() == b"private"
    assert io.read_trace(competing).incomplete


def test_segment_limit_and_queue_overflow_do_not_claim_success(tmp_path: Path) -> None:
    path = tmp_path / "one.pbtrace"
    writer = io.TraceWriter(path, SOURCE, segment_bytes=2200, segments=1)
    row = replace(ROW, raw=b"x" * 600)
    writer.offer(row)
    writer.offer(row)
    assert writer.wait(3) and writer.progress.state == "limit"
    assert writer.progress.confirmed == writer.lost == 1
    assert io.read_trace(path) == Trace(SOURCE, (row,), incomplete=True, lost=1)
    empty = tmp_path / "empty.pbtrace"
    writer = io.TraceWriter(empty, SOURCE, queue_bytes=1)
    writer.offer(ROW)
    assert writer.wait(3) and writer.progress.state == "overflow"
    assert io.read_trace(empty) == Trace(SOURCE, (), incomplete=True, lost=1)
    with pytest.raises(ValueError):
        io.TraceWriter(path, SOURCE, segments=0)


def test_stalled_storage_does_not_block_offer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = Event()
    resume = Event()
    encode = io._encode_record

    def delayed(record: Record) -> dict[str, object]:
        entered.set()
        assert resume.wait(2)
        return encode(record)

    monkeypatch.setattr(io, "_encode_record", delayed)
    writer = io.TraceWriter(tmp_path / "bounded.pbtrace", SOURCE, queue_bytes=ROW.memory_cost)
    try:
        writer.offer(ROW)
        assert entered.wait(2)
        writer.offer(ROW)
    finally:
        resume.set()
    assert writer.wait(3) and writer.progress.state == "overflow"
    assert writer.lost == writer.progress.confirmed == 1


def test_legacy_capture_jsonl_has_no_verifiable_footer(tmp_path: Path) -> None:
    path = tmp_path / "exchange.jsonl"
    second = replace(ROW, mono_ns=40, direction="tx", seq=36, tx_ref=8)
    data = serialize(ROW, "jsonl") + serialize(second, "jsonl")
    path.write_bytes(data)
    assert io.read_trace(path) == Trace(
        Source("s1", "s1"), (ROW, replace(second, elapsed=20, delta=20)), incomplete=True
    )
    for invalid in (
        data.replace(b'"seq": 35', b'"seq": true'),
        data.replace(b'"hex": "ff00"', b'"hex": "x"'),
        data.replace(b'"rx"', b'"bad"'),
        data + serialize(replace(ROW, session="other"), "jsonl"),
        b'{"seq":1,"seq":2}' + b"\n",
        b"[" * 10000 + b"]" * 10000 + b"\n",
    ):
        path.write_bytes(invalid)
        with pytest.raises(ValueError):
            io.read_trace(path)


def test_bounded_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "big.pbtrace"
    io.export_trace(path, Trace(SOURCE, (ROW, ROW)))
    monkeypatch.setattr(io, "_MAX_RECORDS", 1)
    assert io.read_trace(path) == Trace(SOURCE, (ROW,), incomplete=True)
    monkeypatch.setattr(io, "_MAX_LINE", 99)
    with pytest.raises(ValueError):
        io.read_trace(path)


def test_storage_refusals_and_mixed_sources(tmp_path: Path) -> None:
    path = tmp_path / "data.pbtrace"
    with pytest.raises(FileNotFoundError):
        io.read_trace(path)
    with pytest.raises(ValueError):
        io.read_trace(tmp_path)
    tiny = io.TraceWriter(path, SOURCE, segment_bytes=1)
    tiny.stop()
    assert tiny.wait(3) and tiny.progress.state == "limit"
    assert not path.exists()
    writer = io.TraceWriter(path, SOURCE)
    other = replace(ROW, session="s2")
    writer.offer(other)
    assert writer.wait(3) and writer.progress.state == "io_error"
    assert io.read_trace(path) == Trace(SOURCE, (), incomplete=True, lost=1)
    with pytest.raises(ValueError):
        io.export_trace(tmp_path / "other.pbtrace", Trace(SOURCE, (other,)))


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (b'"version":1', b'"version":2'),
        (b'"id":"', b'"id":"x'),
        (b'"filtered":false', b'"filtered":1'),
        (b'"length":2', b'"length":1'),
        (b'"decoded":[]', b'"decoded":{}'),
        (b'"count":1', b'"count":2'),
        (b'"delta":0,', b""),
    ],
)
def test_native_trace_validates_structure_after_crc(
    tmp_path: Path, before: bytes, after: bytes
) -> None:
    path = tmp_path / "raw.pbtrace"
    io.export_trace(path, Trace(SOURCE, (ROW,)))
    changed = path.read_bytes().replace(before, after)
    assert changed != path.read_bytes()
    checksum = 0
    with path.open("wb") as out:
        for line in changed.splitlines():
            body = line[9:]
            checksum = crc32(body, checksum)
            out.write(f"{checksum:08x} ".encode() + body + b"\n")
    with pytest.raises(ValueError):
        io.read_trace(path)


@needs_symlinks
def test_input_links_are_not_followed(tmp_path: Path) -> None:
    real = tmp_path / "real.pbtrace"
    io.export_trace(real, Trace(SOURCE, (ROW,)))
    link = tmp_path / "link.pbtrace"
    link.symlink_to(real)
    with pytest.raises((OSError, ValueError)):
        io.read_trace(link)
    with pytest.raises(OSError):
        io.export_trace(link, Trace(SOURCE, ()))
    assert io.read_trace(real).records == (ROW,)
