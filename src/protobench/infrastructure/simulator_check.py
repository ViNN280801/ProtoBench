"""A small, self-contained meter for the packaged startup check."""

from collections.abc import Callable
from types import ModuleType

from protobench.domain.devices import ChannelKind
from protobench.domain.frame.builder import build
from protobench.domain.receive import Deframer, ReceivePlan
from protobench.domain.resolve.resolver import resolve
from protobench.domain.simulator import Scheduler
from protobench.domain.transport import Chunk
from protobench.infrastructure.formats import Codec
from protobench.infrastructure.formats.device import DeviceCodec


def check_protocol(load: Callable[[str], ModuleType], writer: str) -> bool:
    header = {"format_version": 1, "app": {"version": writer}}
    code = {"id": "cmd", "kind": "code"}
    blocks = [
        code,
        {"id": "reading", "kind": "field", "type": "u8"},
        {
            "id": "check",
            "kind": "checksum",
            "algorithm": "XOR",
            "range": {"from": "cmd", "to": "reading"},
        },
        {"id": "suffix", "kind": "const", "bytes": "0D"},
    ]
    protocol = Codec(load).validate(
        {
            **header,
            "format": "protobench.protocol",
            "protocol": {"id": "meter", "name": "Meter"},
            "defaults": {
                "layout": {"blocks": [code]},
                "receive": {"mode": "terminator", "terminator": "0D"},
            },
            "commands": [
                {
                    "id": "read",
                    "name": "Read",
                    "code": "51",
                    "response": {"match": {"mode": "echo"}, "layout": {"blocks": blocks}},
                }
            ],
        }
    )
    devices = DeviceCodec(load)
    document = devices.validate(
        {
            **header,
            "format": "protobench.device",
            "protocol": "meter",
            "rules": [
                {"id": "answer", "command": "read", "values": {"reading": 42}, "delay_ms": 5}
            ],
        }
    )
    channel = ChannelKind.SERIAL
    clock = Scheduler()
    backend = devices.bind(document, protocol, channel).loopback(clock)
    command = resolve(protocol.protocol, "read", channel=channel)
    request = build(command).wire
    backend.open()
    try:
        if request != b"Q" or backend.write(request, 1) != 1:
            return False
        reply = backend.read(64, 1)
        if reply is None or reply != Chunk(b"Q*{\r") or clock.monotonic_ns() != 5_000_000:
            return False
        frames = Deframer(ReceivePlan.for_command(command)).feed(reply.data, clock.monotonic_ns())
        return len(frames) == 1 and frames[0].matches and frames[0].blocks[1].value == 42
    finally:
        backend.close()
