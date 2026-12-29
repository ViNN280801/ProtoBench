"""Offline lab examples. No scan, socket or physical input is needed."""

from __future__ import annotations

from dataclasses import replace
from io import BytesIO
from struct import pack, unpack
from threading import Event

from protobench.application.exchange import Record
from protobench.application.observation import Source, Trace
from protobench.domain.devices import ChannelKind
from protobench.domain.receive import BlockValue
from protobench.infrastructure.observation_usb import decode

_SECONDS = 1_750_000_000
ROUTER = "192.0.2.1"
PORT = 41000
HOST_ENDPOINT = "192.0.2.9:49152"
ROUTER_ENDPOINT = f"{ROUTER}:{PORT}"
# Ethernet, IPv4 and UDP with illustrative application markers on TEST-NET-1.
QUERY = (
    bytes.fromhex(
        "020000000022 020000000011 0800 4500002e123400004011e480 c0000209 c0000201 c000a028001ad92f"
    )
    + b"LAB HOST QUERY 001"
)
ANSWER = (
    bytes.fromhex(
        "020000000011 020000000022 0800 4500002e567800004011a03c c0000201 c0000209 a028c000001aec40"
    )
    + b"LAB ROUTER ACK 001"
)

# USB HID 1.11 Appendix B.2 boot mouse. Only this example promises that layout.
_REPORTS = (bytes.fromhex("00 05 FE"), bytes.fromhex("00 FC 03"))


def mouse_capture() -> bytes:
    """An interrupt IN submission carries no payload, its completion carries the report."""
    stream = bytearray(pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 249))
    for i, report in enumerate(_REPORTS):
        for completed, raw in enumerate((b"", report)):
            header = pack("<HQIHBHHBBI", 27, i + 1, 0, 9, completed, 2, 3, 0x81, 1, len(raw))
            size = len(header) + len(raw)
            stream.extend(pack("<4I", _SECONDS, 8000 * i + completed * 1000, size, size))
            stream.extend(header + raw)
    return bytes(stream)


def mouse_example() -> Trace:
    """Annotate the two known artificial reports for the existing field inspector."""
    source = Source("demo-hid", "DEMO · USB mouse", protocol="HID", origin="USBPcap")
    rows: list[Record] = []
    finished = Event()

    def append(row: Record) -> None:
        if row.direction == "event":
            return
        if row.raw:
            fields = tuple(
                BlockValue(key, key, "i8", i, i + 1, value, row.raw[i : i + 1])
                for i, (key, value) in enumerate(
                    zip(("dX", "dY"), unpack("bb", row.raw[1:]), strict=True), 1
                )
            )
            row = replace(row, decoded=fields)
        rows.append(replace(row, session=source.session))
        if len(rows) == 2 * len(_REPORTS):
            finished.set()

    decode(BytesIO(mouse_capture()), 2, 3, ChannelKind.HID, append, finished)
    return Trace(source, tuple(rows))


def router_example() -> Trace:
    source = Source("demo-udp", "DEMO · UDP router", address=ROUTER_ENDPOINT, protocol="UDP")
    rows: list[Record] = []
    for i, (direction, frame) in enumerate((("tx", QUERY), ("rx", ANSWER))):
        elapsed = i * 3_000_000
        wall = _SECONDS * 1_000_000_000 + elapsed
        payload = BlockValue("UDP", "UDP data", "bytes", 42, len(frame), frame[42:], frame[42:])
        rows.append(
            Record(
                source.session,
                i + 1,
                wall,
                wall,
                ChannelKind.UDP,
                direction,
                frame,
                peer=ROUTER_ENDPOINT,
                local=HOST_ENDPOINT,
                elapsed=elapsed,
                delta=elapsed,
                decoded=(payload,),
            )
        )
    return Trace(source, tuple(rows))
