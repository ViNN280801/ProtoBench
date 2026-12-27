"""Synthetic USBPcap streams. No driver, USB devices or privileges required."""

from __future__ import annotations

from dataclasses import replace
from io import BytesIO
from pathlib import Path
from struct import pack
from threading import Event

import pytest

from protobench.application.exchange import Record
from protobench.application.observation import Source, Trace
from protobench.domain.devices import ChannelKind
from protobench.infrastructure.observation import export_trace, read_trace
from protobench.infrastructure.observation_usb import decode

_USB = ChannelKind.USB
_IRP = 0xD529D5DB83AE4471
_STAMP = 1_812_345_678


def _file(
    order: str = "<",
    magic: int = 0xA1B2C3D4,
    minor: int = 4,
    link: int = 249,
    snap: int = 65535,
) -> bytes:
    return pack(order + "IHHIIII", magic, 2, minor, 0, 0, snap, link)


def _packet(
    data: bytes = b"",
    *,
    order: str = "<",
    stamp: int = 123,
    bus: int = 1,
    device: int = 7,
    endpoint: int = 0x02,
    info: int = 0,
    irp: int = _IRP,
    status: int = 0,
    transfer: int = 3,
    extra: bytes = b"",
    length: int | None = None,
    header: int | None = None,
    original: int | None = None,
) -> bytes:
    length = len(data) if length is None else length
    head = pack(
        "<HQIHBHHBBI",
        27 + len(extra) if header is None else header,
        irp,
        status,
        9,
        info,
        bus,
        device,
        endpoint,
        transfer,
        length,
    )
    saved = head + extra + data
    size = 27 + len(extra) + length if original is None else original
    return pack(order + "IIII", _STAMP, stamp, len(saved), size) + saved


class _Chunks(BytesIO):
    def read(self, n: int | None = -1) -> bytes:
        assert n is not None and n >= 0
        return super().read(min(n, 5))


def _rows(blob: bytes, kind: ChannelKind = _USB, metadata: bool = False) -> list[Record]:
    rows: list[Record] = []
    with pytest.raises(EOFError):
        decode(_Chunks(blob), 1, 7, kind, rows.append, Event(), metadata_only=metadata)
    return rows


@pytest.mark.parametrize(
    ("order", "magic", "scale"), [("<", 0xA1B2C3D4, 1000), (">", 0xA1B23C4D, 1)]
)
@pytest.mark.parametrize("kind", [_USB, ChannelKind.SERIAL, ChannelKind.HID])
def test_stream_preserves_times_bytes_and_private_transaction_refs(
    order: str, magic: int, scale: int, kind: ChannelKind
) -> None:
    rows = _rows(
        _file(order, magic)
        + _packet(b"\x00\xff", order=order, status=0xDEAD)
        + _packet(order=order, endpoint=0x81, irp=7, stamp=127)
        + _packet(order=order, info=1, stamp=128)
        + _packet(b"\x01\x00", endpoint=0x81, order=order, info=1, irp=7, stamp=130)
        + _packet(b"new", order=order, stamp=132),
        kind,
    )
    ready, tx, poll, ack, rx, again = rows
    assert ready.direction == "event" and ready.event == "observation.ready"
    assert [r.seq for r in rows] == [1, 2, 3, 4, 5, 6]
    assert all(r.session == "" and r.channel is kind and not r.error for r in rows)
    assert tx.direction == poll.direction == "tx" and rx.direction == ack.direction == "rx"
    assert [r.raw for r in rows] == [b"", b"\x00\xff", b"", b"", b"\x01\x00", b"new"]
    assert tx.peer == ack.peer == "EP 0x02" and rx.peer == poll.peer == "EP 0x81"
    assert tx.tx_ref == ack.tx_ref and tx.tx_ref is not None
    assert rx.tx_ref == poll.tx_ref and rx.tx_ref is not None
    assert len({tx.tx_ref, rx.tx_ref, again.tx_ref}) == 3
    assert str(_IRP) not in repr(rows) and f"{_IRP:x}" not in repr(rows).lower()
    assert tx.wall_ns == _STAMP * 1_000_000_000 + 123 * scale
    assert tx.elapsed == tx.delta == 0 and rx.elapsed == 7 * scale and rx.delta == 2 * scale


def test_status_and_snaplen_keep_available_payload() -> None:
    rows = _rows(_file() + _packet(b"\xca\xfe", endpoint=0x81, info=1, status=0xC0000001, length=5))
    row = rows[1]
    assert row.error and row.raw == b"\xca\xfe" and row.tx_ref is None
    assert "0xC0000001" in row.problem and "2/5 B" in row.problem


def test_metadata_only_never_emits_report_contents_even_on_error(tmp_path: Path) -> None:
    secret = b"PRIVATE-REPORT"
    rows = _rows(
        _file()
        + _packet(secret, transfer=1, endpoint=0x81, info=1)
        + _packet(secret, transfer=1, endpoint=0x81, info=1, status=0xC0000002, length=90),
        ChannelKind.HID,
        metadata=True,
    )
    assert all(not r.raw and not r.decoded and not r.frames for r in rows)
    assert rows[1].event == f"USB [{len(secret)} B]" and not rows[1].error
    assert rows[2].error and f"{len(secret)}/90 B" in rows[2].event
    assert "0xC0000002" in rows[2].event
    assert secret.decode() not in repr(rows) and secret.hex() not in repr(rows).lower()

    dump = tmp_path / "metadata.pbtrace"
    records = tuple(replace(r, session="test") for r in rows)
    trace = Trace(Source("test", "HID"), records)
    export_trace(dump, trace)
    assert read_trace(dump) == trace
    archive = dump.read_bytes().lower()
    assert secret.lower() not in archive and secret.hex().encode() not in archive
    assert str(_IRP).encode() not in archive and f"{_IRP:x}".encode() not in archive


def test_control_setup_data_and_completion_share_a_reference() -> None:
    setup = bytes.fromhex("80 06 00 01 00 00 12 00")
    rows = _rows(
        _file()
        + _packet(setup, endpoint=0x80, transfer=2, extra=b"\x00")
        + _packet(b"old", endpoint=0x80, transfer=2, extra=b"\x01", info=1)
        + _packet(endpoint=0, transfer=2, extra=b"\x02", info=1)
        + _packet(setup, endpoint=0x80, transfer=2, extra=b"\x00")
        + _packet(b"new", endpoint=0x80, transfer=2, extra=b"\x03", info=1)
    )
    _, start, data, status, request, reply = rows
    assert start.tx_ref == data.tx_ref == status.tx_ref and start.tx_ref is not None
    assert request.tx_ref == reply.tx_ref and request.tx_ref != start.tx_ref
    assert start.raw == setup and start.direction == "tx" and reply.direction == "rx"
    assert data.raw == b"old" and reply.raw == b"new"


def test_isochronous_errors_and_unknown_driver_events() -> None:
    iso = pack("<6I", 123, 1, 1, 0, 3, 0xC0000003)
    rows = _rows(
        _file()
        + _packet(b"abc", endpoint=0x83, transfer=0, extra=iso, info=1)
        + _packet(endpoint=0xFF, transfer=0xFF)
        + _packet(endpoint=0, transfer=0xFE, info=1)
    )
    assert rows[1].raw == b"abc" and rows[1].error and "0xC0000003" in rows[1].problem
    assert len(rows) == 4


def test_isochronous_status_is_meaningful_only_on_completion() -> None:
    extra = pack("<6I", 123, 1, 1, 0, 3, 0)
    rows = _rows(
        _file()
        + _packet(b"abc", transfer=0, extra=extra)
        + _packet(transfer=0, extra=extra, info=1)
        + _packet(transfer=0, extra=pack("<6I", 124, 1, 0, 0, 0, 0), info=1)
    )
    assert not rows[1].error and rows[1].raw == b"abc"
    assert rows[2].error and rows[2].problem == "ISO [1/1]"
    assert not rows[3].error


def test_pending_irps_are_bounded_and_not_paired_with_another_endpoint() -> None:
    pending = b"".join(_packet(irp=i) for i in range(1, 4098))
    rows = _rows(
        _file()
        + pending
        + _packet(irp=1, info=1)
        + _packet(irp=2, info=1, endpoint=0x83)
        + _packet(irp=4097, info=1)
    )
    assert rows[-3].tx_ref is None and rows[-2].tx_ref is None
    assert rows[-1].tx_ref == rows[-4].tx_ref


@pytest.mark.parametrize("header", [_file(magic=5), _file(minor=3), _file(link=1), _file(snap=26)])
def test_no_ready_until_validated(header: bytes) -> None:
    rows: list[Record] = []
    with pytest.raises(ValueError):
        decode(BytesIO(header), 1, 7, _USB, rows.append, Event())
    assert not rows


@pytest.mark.parametrize(
    ("bus", "device", "kind"),
    [(-1, 7, _USB), (1, 0, _USB), (1, 128, _USB), (1, 7, ChannelKind.UDP)],
)
def test_bad_target_never_starts(bus: int, device: int, kind: ChannelKind) -> None:
    with pytest.raises(ValueError):
        decode(BytesIO(), bus, device, kind, lambda _: None, Event())


@pytest.mark.parametrize(
    "packet",
    [
        _packet(b"other", device=8),
        _packet(b"other", bus=2),
        _packet(b"other", device=0),
        _packet(stamp=1_000_000),
        _packet(header=26),
        _packet(header=29),
        _packet(original=28),
        _packet(b"x", original=27),
        _packet(info=2),
        _packet(endpoint=0x56),
        _packet(transfer=4),
        _packet(transfer=0, extra=bytes(5)),
        _packet(transfer=0, extra=pack("<III", 0, 5, 0)),
        _packet(transfer=1, extra=b"x"),
        _packet(transfer=2),
        _packet(transfer=2, extra=b"\x04"),
        _packet(transfer=2, extra=b"\x00", length=7),
        _packet(transfer=2, extra=b"\x02", length=2),
        pack("<4I", _STAMP, 0, 26, 26),
        pack("<4I", _STAMP, 0, 65536, 65536),
    ],
)
def test_reject_before_publishing_offending_packet(packet: bytes) -> None:
    rows: list[Record] = []
    with pytest.raises(ValueError):
        decode(BytesIO(_file() + _packet(b"safe") + packet), 1, 7, _USB, rows.append, Event())
    assert [r.raw for r in rows] == [b"", b"safe"]


def test_huge_length_rejected_before_read_or_allocation() -> None:
    size = 0xFFFFFFFE
    with pytest.raises(ValueError):
        decode(
            BytesIO(_file(snap=size) + pack("<4I", 0, 0, size, size)),
            1,
            7,
            _USB,
            lambda _: None,
            Event(),
        )


def test_eof_within_headers_and_payload_never_fabricates_a_packet() -> None:
    blob = _file() + _packet(b"abc", transfer=1)
    for i in range(len(blob)):
        assert len(_rows(blob[:i])) == int(i >= 24)


def test_stop_returns_without_consuming_more_packets() -> None:
    stopped = Event()
    stream = BytesIO(_file() + _packet(b"ignored"))
    decode(stream, 1, 7, _USB, lambda _: stopped.set(), stopped)
    assert stream.tell() == 24
    decode(stream, 1, 7, _USB, lambda _: None, stopped)
    assert stream.tell() == 24


@pytest.mark.parametrize("position", [24, 70])
def test_stop_during_read_skips_the_interrupted_row(position: int) -> None:
    stopped = Event()

    class Interrupt(BytesIO):
        def read(self, n: int | None = -1) -> bytes:
            data = super().read(n)
            if self.tell() >= position:
                stopped.set()
            return data

    rows: list[Record] = []
    decode(Interrupt(_file() + _packet(b"abcd")), 1, 7, _USB, rows.append, stopped)
    assert len(rows) == int(position > 24)
