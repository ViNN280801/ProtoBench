from __future__ import annotations
from pathlib import Path
import struct
import pytest
from protobench.application.exchange import Capture, Record
from protobench.domain.devices import ChannelKind
from protobench.infrastructure.capture import Writer
from protobench.infrastructure.pcapng import packet, header


from collections.abc import Iterator


def blocks(blob: bytes) -> Iterator[tuple[int, bytes]]:
    while blob:
        code, n = struct.unpack_from("<II", blob)
        assert n >= 12 and n % 4 == 0 and n <= len(blob)
        assert int.from_bytes(blob[n - 4 : n], "little") == n
        yield code, blob[8 : n - 4]
        blob = blob[n:]


def sample(kind: ChannelKind = ChannelKind.TCP_CLIENT, raw: bytes = b"123") -> Record:
    return Record(
        "s1", 1, 100, 1720000123456789000, kind, "rx", raw, "127.0.0.1:5000", "127.0.0.1:6000"
    )


@pytest.mark.parametrize(
    ("kind", "link"),
    [
        (ChannelKind.TCP_CLIENT, 252),
        (ChannelKind.TCP_SERVER, 252),
        (ChannelKind.UDP, 101),
        (ChannelKind.ETHERNET, 1),
    ],
)
def test_reader(kind: ChannelKind, link: int) -> None:
    r = sample(kind, b"abcdefghijklmn")
    shb, idb, epb = list(blocks(header(kind) + packet(r)))
    assert [b[0] for b in (shb, idb, epb)] == [0x0A0D0D0A, 1, 6]
    assert int.from_bytes(idb[1][:2], "little") == link
    interface, hi, lo, n, orig = struct.unpack_from("<IIIII", epb[1])
    assert interface == 0 and n == orig and (hi << 32) + lo == r.wall_ns // 1000
    body = epb[1][20 : 20 + n]
    assert body.endswith(r.raw)
    opts = epb[1][20 + ((n + 3) // 4) * 4 :]
    assert b"seq=1" in opts and struct.pack("<HHI", 2, 4, 1) in opts
    if link == 252:
        assert body[: -len(r.raw)] == bytes.fromhex("000c00046461746100000000")
    if link == 1:
        assert body == r.raw


def test_unsupported_and_bounds() -> None:
    with pytest.raises(ValueError):
        header(ChannelKind.SERIAL)
    with pytest.raises(ValueError):
        packet(sample(ChannelKind.UDP, b"x" * 65508))
    with pytest.raises(ValueError):
        packet(sample(ChannelKind.ETHERNET))


def test_rotate(tmp_path: Path) -> None:
    writer = Writer(Capture(str(tmp_path), "s1", "bin", segment_bytes=3, segments=2))
    for _ in range(3):
        writer.offer(sample())
    writer.stop()
    assert writer.wait(2)
    assert writer.progress.state == "limit"
    assert [p.read_bytes() for p in sorted(tmp_path.iterdir())] == [b"123"] * 2


def test_snapshot(tmp_path: Path) -> None:
    writer = Writer(Capture(str(tmp_path), "s1", "pcapng", snapshot=(sample(),)))
    assert writer.wait(2)
    assert writer.progress.state == "done" and writer.progress.confirmed == 1
    (path,) = tmp_path.iterdir()
    assert len(list(blocks(path.read_bytes()))) == 3


def test_datagrams_match_tshark_5_0_1_checked_vectors() -> None:
    from dataclasses import replace
    from protobench.infrastructure.pcapng import udp

    r = replace(
        sample(ChannelKind.UDP, b"\0\xffA"), peer="127.0.0.1:25252", local="127.0.0.2:42424"
    )
    assert udp(r) == bytes.fromhex("4500001f0000000040117ccb7f0000017f00000262a4a5b8000bb77800ff41")
    v6 = replace(r, peer="[2001:db8::1]:25252", local="[2001:db8::2]:42424")
    assert udp(v6) == bytes.fromhex(
        "60000000000b114020010db800000000000000000000000120010db8000000000000000000000002"
        "62a4a5b8000b5a0700ff41"
    )
    for initial, size in ((r, 65507), (v6, 65527)):
        assert udp(replace(initial, direction="tx", raw=b"x" * size)).endswith(b"x" * size)
        with pytest.raises(ValueError):
            udp(replace(initial, raw=b"x" * (size + 1)))
    with pytest.raises(ValueError):
        udp(replace(r, local="0.0.0.0:1234"))
    with pytest.raises(ValueError):
        udp(replace(r, peer=v6.peer))


def test_bounds_and_directions() -> None:
    from dataclasses import replace
    from protobench.infrastructure.pcapng import MAX_PACKET

    base = replace(sample(), direction="tx", tls=True)
    assert b"TLS plaintext" in packet(base)
    assert struct.pack("<HHI", 2, 4, 2) in packet(base)
    assert packet(replace(base, event="state")) == b""
    assert packet(replace(base, raw=b"a" * (MAX_PACKET - 12)))
    with pytest.raises(ValueError):
        packet(replace(base, raw=b"a" * (MAX_PACKET - 11)))


def test_capture_empty_and_rolls_with_change_of_transport(tmp_path: Path) -> None:
    options = Capture(str(tmp_path), "s1", "pcapng", channel=ChannelKind.UDP)
    writer = Writer(options)
    writer.stop()
    assert writer.wait(2)
    (first,) = tmp_path.iterdir()
    assert [key for key, _ in blocks(first.read_bytes())] == [0x0A0D0D0A, 1]
    writer = Writer(options)
    writer.offer(sample(ChannelKind.UDP, b""))
    writer.offer(sample())
    writer.stop()
    assert writer.wait(2) and writer.progress.segment == 2
    assert len(list(tmp_path.iterdir())) == 3


def test_limits_do_not_delete(tmp_path: Path) -> None:
    w = Writer(Capture(str(tmp_path), "s1", "bin", segment_bytes=3, segments=101))
    for _ in range(102):
        w.offer(sample())
    w.stop()
    assert w.wait(5) and w.progress.state == "limit"
    assert len(list(tmp_path.iterdir())) == 101
    big = Writer(Capture(str(tmp_path), "s1", "csv", segment_bytes=2))
    big.stop()
    assert big.wait(2) and big.progress.state == "invalid"


@pytest.mark.parametrize(
    ("clock", "view", "precision"),
    [("unknown", "hex", 6), ("relative", "unknown", 6), ("absolute", "ascii", 10)],
)
def test_invalid_text_options_do_not_start_a_file(
    tmp_path: Path, clock: str, view: str, precision: int
) -> None:
    from protobench.infrastructure.capture import serialize

    existing = tmp_path / "existing.txt"
    existing.write_bytes(b"previous")
    options = Capture(str(tmp_path), "s1", "txt", view, clock, precision, snapshot=(sample(),))
    writer = Writer(options)
    assert writer.wait(2)
    assert writer.progress.state == "invalid"
    assert writer.progress.segment == writer.progress.confirmed == 0
    assert list(tmp_path.iterdir()) == [existing]
    assert existing.read_bytes() == b"previous"
    with pytest.raises(ValueError):
        serialize(sample(), "txt", view, clock, precision)


def test_unknown_export_format_is_rejected() -> None:
    from protobench.infrastructure.capture import serialize

    with pytest.raises(ValueError):
        serialize(sample(), "unknown")
