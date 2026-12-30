"""Encode a synthetic echo, then decode it in two chunks. No device is needed."""

from protobench_core import ChannelKind
from protobench_frames import (
    Checksum,
    Code,
    Command,
    Const,
    Deframer,
    Protocol,
    Receive,
    ReceivePlan,
    Settings,
    SpanRange,
    build_frame,
    resolve_command,
)


def main() -> None:
    # One command byte, eight data bytes and a little-endian CRC.
    layout = (
        Code("command"),
        Const("body", b"23456789"),
        Checksum("crc", SpanRange("command", "body"), "CRC-16/MODBUS", byte_order="little"),
    )
    protocol = Protocol(
        blocks=layout,
        commands=(Command("echo", b"1", response=layout),),
        settings=Settings(receive=Receive("fixed", size=11)),
    )
    command = resolve_command(protocol, "echo", channel=ChannelKind.SERIAL)
    packet = build_frame(command)
    if packet.issues:
        raise ValueError(packet.issues)

    print(packet.wire.hex(" "))
    stream = Deframer(ReceivePlan.for_command(command))
    # The first chunk ends between the two CRC bytes. Times are in nanoseconds.
    events = stream.feed(packet.wire[:-1], 0)
    events.extend(stream.feed(packet.wire[-1:], 100))
    events.extend(stream.finish(200))
    (reply,) = events
    if reply.problem or not reply.matches:
        raise ValueError(reply.problem or "Unexpected echo")
    print("Decoded one complete frame.")


if __name__ == "__main__":
    main()
