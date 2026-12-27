"""Read a single preselected device from a USBPcap classic pcap stream.

USBPcap's packed headers are always little-endian, independently of the
pcap container. See https://desowin.org/usbpcap/captureformat.html
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from struct import Struct, unpack_from
from threading import Event
from time import time_ns
from typing import BinaryIO, NamedTuple

from protobench.application.exchange import MIB, Record
from protobench.domain.devices import ChannelKind

_USB = Struct("<HQIHBHHBBI")
_ISO = Struct("<III")
_LINKTYPE_USBPCAP = 249
_MAX_CAPTURED = 4 * MIB - 4096  # Allow for hex and metadata in an 8 MiB trace line.
_MAX_PENDING = 4096
type _Pending = OrderedDict[int, tuple[int, int]]
type _Args = tuple[tuple[str, str], ...]
_MAGIC = {
    b"\xd4\xc3\xb2\xa1": ("<", 1000),
    b"\xa1\xb2\xc3\xd4": (">", 1000),
    b"\x4d\x3c\xb2\xa1": ("<", 1),
    b"\xa1\xb2\x3c\x4d": (">", 1),
}


def _read(stream: BinaryIO, size: int, *, discard: bool = False) -> bytes:
    """Read exactly one bounded field, discarding private reports in small chunks."""
    data = bytearray()
    while size:
        chunk = stream.read(min(size, 65536))
        if not chunk:
            raise EOFError("USBPcap stream closed")
        if not discard:
            data.extend(chunk)
        size -= len(chunk)
    return bytes(data)


class _Pcap(NamedTuple):
    packet: Struct
    scale: int
    limit: int

    def next_header(self, stream: BinaryIO) -> tuple[int, int, int]:
        sec, sub, saved, size = self.packet.unpack(_read(stream, self.packet.size))
        if not _USB.size <= saved <= min(self.limit, size) or sub * self.scale >= 1_000_000_000:
            raise ValueError("invalid pcap record")
        return sec * 1_000_000_000 + sub * self.scale, saved, size


def _file_header(stream: BinaryIO) -> _Pcap:
    header = _read(stream, 24)
    spec = _MAGIC.get(header[:4])
    if spec is None:
        raise ValueError("unsupported pcap magic")
    order, scale = spec
    major, minor, snap, link = unpack_from(order + "HH8xII", header, 4)
    if (major, minor) != (2, 4) or link != _LINKTYPE_USBPCAP or snap < _USB.size:
        raise ValueError("expected a USBPcap 2.4 stream")
    return _Pcap(Struct(order + "IIII"), scale, min(snap, _MAX_CAPTURED))


class _Urb(NamedTuple):
    header: int
    irp: int
    status: int
    function: int
    info: int
    bus: int
    device: int
    endpoint: int
    transfer: int
    length: int

    def check(self, bus: int, device: int, saved: int, size: int) -> None:
        if self.bus != bus or self.device != device:
            raise ValueError("unexpected USB device")
        # 0xFF is the driver's sentinel for an unresolved endpoint.
        if self.endpoint != 0xFF and self.endpoint & 0x70:
            raise ValueError("invalid USB endpoint")
        if not _USB.size <= self.header <= saved or self.header + self.length != size:
            raise ValueError("inconsistent USBPcap packet lengths")
        if self.info > 1 or self.transfer not in (0, 1, 2, 3, 0xFE, 0xFF):
            raise ValueError("invalid USBPcap transfer")


def _iso_problem(extra: bytes, completed: bool) -> str:
    # Windows ULONG is 32 bits. Both the prefix and each descriptor are 12 bytes.
    if len(extra) < _ISO.size:
        raise ValueError("missing isochronous header")
    _, count, errors = _ISO.unpack_from(extra)
    if len(extra) != (count + 1) * _ISO.size:
        raise ValueError("inconsistent isochronous packet count")
    if completed:
        for _, _, status in _ISO.iter_unpack(extra[_ISO.size :]):
            if status:
                return f"ISO USBD_STATUS=0x{status:08X}"
        if errors:
            return f"ISO [{errors}/{count}]"
    return ""


def _stage(urb: _Urb, extra: bytes) -> tuple[int | None, str]:
    if urb.transfer == 0:
        return None, _iso_problem(extra, bool(urb.info))
    if urb.transfer == 2:
        if len(extra) != 1 or extra[0] > 3:
            raise ValueError("invalid USB control stage")
        if (extra[0] == 0 and urb.length < 8) or (extra[0] == 2 and urb.length):
            raise ValueError("invalid USB control length")
        return extra[0], ""
    if extra:
        raise ValueError("unexpected USB transfer header")
    return None, ""


def _reference(pending: _Pending, urb: _Urb, stage: int | None, seq: int) -> int | None:
    # Keep the OS pointer private. Only the local submission sequence leaves this module.
    # Legacy control DATA can be a separate packet between SETUP and STATUS.
    endpoint = urb.endpoint if stage is None else urb.endpoint & 0x0F
    if urb.info or stage in (1, 2, 3):
        match = pending.get(urb.irp) if stage == 1 else pending.pop(urb.irp, None)
        return match[1] if match and match[0] == endpoint else None
    pending[urb.irp] = endpoint, seq
    pending.move_to_end(urb.irp)
    if len(pending) > _MAX_PENDING:
        pending.popitem(last=False)
    return seq


def _details(
    urb: _Urb, stage: int | None, iso: str, count: int, metadata_only: bool
) -> tuple[_Args, str, bool]:
    args = [
        ("transfer", str(urb.transfer)),
        ("function", f"0x{urb.function:04X}"),
        ("captured", str(count)),
        ("length", str(urb.length)),
    ]
    if stage is not None:
        args.append(("stage", str(stage)))
    issues: list[str] = []
    if count < urb.length:
        issues.append(f"USB [{count}/{urb.length} B]")
    elif metadata_only:
        issues.append(f"USB [{count} B]")
    if urb.info:
        args.append(("status", f"0x{urb.status:08X}"))
        if urb.status:
            issues.append(f"USBD_STATUS=0x{urb.status:08X}")
    if iso:
        issues.append(iso)
    error = count < urb.length or bool(urb.info and urb.status) or bool(iso)
    return tuple(args), " ".join(issues), error


def decode(
    stream: BinaryIO,
    bus: int,
    device: int,
    kind: ChannelKind,
    emit: Callable[[Record], None],
    stopped: Event,
    *,
    metadata_only: bool = False,
) -> None:
    """Emit complete records. The owner closes the stream to interrupt a blocked read."""
    if (
        type(bus) is not int
        or type(device) is not int
        or not 0 <= bus <= 65535
        or not 1 <= device <= 127
    ):
        raise ValueError("expected a single USB address")
    if kind not in (ChannelKind.USB, ChannelKind.HID, ChannelKind.SERIAL):
        raise ValueError("expected a USB-backed channel")
    if stopped.is_set():
        return
    pcap = _file_header(stream)
    if stopped.is_set():
        return
    now = time_ns()
    emit(Record("", 1, now, now, kind, "event", event="observation.ready"))
    pending: _Pending = OrderedDict()
    first: int | None = None
    previous = 0
    seq = 1
    while not stopped.is_set():
        wall, saved, size = pcap.next_header(stream)
        urb = _Urb(*_USB.unpack(_read(stream, _USB.size)))
        urb.check(bus, device, saved, size)
        stage, iso = _stage(urb, _read(stream, urb.header - _USB.size))
        count = saved - urb.header
        raw = _read(stream, count, discard=metadata_only)
        args, detail, error = _details(urb, stage, iso, count, metadata_only)
        if stopped.is_set():
            break
        if first is None:
            first = previous = wall
        seq += 1
        # USBPcap reports submissions and completions. An IN request is still a
        # submission, e.g. its control SETUP bytes travel from host to device.
        emit(
            Record(
                "",
                seq,
                wall,
                wall,
                kind,
                "rx" if urb.info else "tx",
                raw,
                peer=f"EP 0x{urb.endpoint:02X}",
                tx_ref=_reference(pending, urb, stage, seq),
                event=detail if metadata_only else "",
                args=args,
                error=error,
                elapsed=wall - first,
                delta=wall - previous,
                problem="" if metadata_only else detail,
            )
        )
        previous = wall
