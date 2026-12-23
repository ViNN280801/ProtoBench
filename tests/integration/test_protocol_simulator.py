"""Synthetic wire vectors for one command on message and stream channels."""

import socket

import pytest

from device_samples import codec, protocols, scenario, simulate
from protobench.domain.devices import ChannelKind
from protobench.domain.formats.descriptors import Tree
from protobench.domain.frame.builder import build
from protobench.domain.receive import Deframer, ReceivePlan
from protobench.domain.resolve.resolver import resolve
from protobench.domain.simulator import Scheduler
from protobench.domain.transport import Chunk
from protobench.infrastructure.formats import FormatError
from protobench.infrastructure.simulator_net import tcp_server, udp_server

pytestmark = pytest.mark.integration

DATA = b"\xa5" + bytes(34)
BINARY = b"\x02\x18\x00", b"\x25\x18\x00" + DATA
TEXT = b"&180009\r", b"&1800A5" + b"0" * 68 + b"7D\r"


def two_channels() -> Tree:
    extent = {"from": "cmd", "to": "data"}
    header = [
        {"id": "n", "kind": "length", "size": 1, "range": extent},
        {"id": "cmd", "kind": "code"},
    ]
    status = {"id": "es", "kind": "field", "type": "u8"}
    ops = [
        {"id": "drop", "op": "remove", "block": "n"},
        {"id": "prefix", "op": "insert", "block": {"id": "start", "kind": "const", "bytes": "26"}},
        *(
            {"id": key, "op": "set", "block": key, "props": {"representation": "hex_upper"}}
            for key in ("cmd", "es", "data")
        ),
        {
            "id": "xor",
            "op": "insert",
            "after": "data",
            "block": {
                "id": "sm",
                "kind": "checksum",
                "algorithm": "XOR",
                "form": "hex_upper",
                "range": extent,
            },
        },
        {
            "id": "end",
            "op": "insert",
            "after": "sm",
            "block": {"id": "cr", "kind": "const", "bytes": "0D"},
        },
    ]
    return {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "1.0.0.0"},
        "protocol": {"id": "meter", "name": "Two channels"},
        "defaults": {
            "layout": {
                "blocks": [*header, status | {"value": 0}, {"id": "data", "kind": "payload"}]
            }
        },
        "commands": [
            {
                "id": "read",
                "name": "Read",
                "code": "18",
                "payload": [],
                "response": {
                    "match": {"mode": "echo"},
                    "layout": {
                        "blocks": [
                            *header,
                            status,
                            {"id": "data", "kind": "field", "type": "bytes", "size": 35},
                        ]
                    },
                },
            }
        ],
        "variants": [
            {
                "id": "bin",
                "kinds": ["hid"],
                "overrides": {"settings": {"receive": {"mode": "none"}}},
            },
            {
                "id": "text",
                "kinds": ["serial", "tcp_client", "tcp_server"],
                "overrides": {
                    "settings": {"receive": {"mode": "terminator", "terminator": "0D"}},
                    "layout": ops,
                    "response_layout": ops,
                },
            },
        ],
    }


VALUES = {"values": {"es": 0, "data": DATA.hex(" ").upper()}}


@pytest.mark.parametrize(
    ("kind", "vectors"),
    [
        (ChannelKind.HID, BINARY),
        (ChannelKind.SERIAL, TEXT),
        (ChannelKind.TCP_CLIENT, TEXT),
        (ChannelKind.TCP_SERVER, TEXT),
    ],
)
def test_same_command_two_channel_variants(kind: ChannelKind, vectors: tuple[bytes, bytes]) -> None:
    protocol = protocols.validate(two_channels())
    doc = codec.validate(scenario(VALUES))
    sim = codec.bind(doc, protocol, kind)
    command = resolve(protocol.protocol, "read", channel=kind)
    request, expected = vectors
    assert build(command).wire == request

    clock = Scheduler()
    backend = sim.loopback(clock)
    backend.open()
    backend.write(request[:-1] + b"!", 1)
    assert backend.read(100, 0) is None
    assert backend.write(request, 1) == len(request)
    assert backend.read(100, 1) == Chunk(expected)
    backend.close()

    hid = kind == ChannelKind.HID
    wire = expected.ljust(64, b"\0") if hid else expected
    plan = ReceivePlan.for_command(command, message=hid, padded=hid)
    for i in range(len(wire) + 1):
        parser = Deframer(plan)
        frames = parser.feed(wire[:i], 1, complete=False) + parser.feed(wire[i:], 2)
        (frame,) = frames
        assert frame.matches and frame.problem is None
        fields = {item.id: item.value for item in frame.blocks}
        assert (fields["es"], fields["data"]) == (0, DATA)


def test_wrong_variant_or_nonexistent_checksum_is_a_binding_error() -> None:
    protocol = protocols.validate(two_channels())
    with pytest.raises(FormatError, match="frame.error.variant"):
        codec.bind(codec.validate(scenario(VALUES)), protocol, ChannelKind.UDP)
    doc = codec.validate(scenario(VALUES | {"fault": "wrong_checksum"}))
    with pytest.raises(FormatError, match="frame.error.reference"):
        codec.bind(doc, protocol, ChannelKind.HID)
    sim = codec.bind(doc, protocol, ChannelKind.SERIAL)
    sim.device.consume(TEXT[0], 0)
    assert sim.device.produce(100, 0) == Chunk(TEXT[1][:-3] + b"0D\r")


def test_fragmented_requests_on_tcp_loopback_and_whole_udp_message() -> None:
    sim = simulate({"values": {"reading": 42}})
    with tcp_server(sim.device, faults=sim.faults) as server:
        with socket.create_connection(("127.0.0.1", server.port), timeout=2) as sock:
            sock.sendall(b"Q")
            server.poll(1)
            sock.sendall(b"\x01")
            server.poll(1)
            with sock.makefile("rb") as reader:
                assert reader.read(5) == b"Q\x00*{\r"
    with udp_server(sim.device, faults=sim.faults) as server:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(2)
            sock.sendto(b"Q\x01", ("127.0.0.1", server.port))
            server.poll(1)
            assert sock.recv(10) == b"Q\x00*{\r"


def test_udp_attachment_checks_other_variants() -> None:
    oversized = simulate({"fault": "garbage", "garbage": bytes(65508).hex(" ")})
    with pytest.raises(FormatError, match="formats.limit"), udp_server(oversized.device):
        pytest.fail("oversized reply admitted")


def test_udp_honors_explicit_trickle_fault() -> None:
    sim = simulate({"values": {"reading": 42}}, link={"chunk_size": 3})
    with udp_server(sim.device, faults=sim.faults) as server:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(2)
            sock.sendto(b"Q\x01", ("127.0.0.1", server.port))
            for piece in (b"Q\x00*", b"{\r"):
                assert server.poll(1)
                assert sock.recv(10) == piece


@pytest.mark.parametrize("mode", ["udp", "tcp", "tcp-partial"])
def test_reset_invalidates_unsent_response_before_the_next_poll(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    import select
    from types import SimpleNamespace
    from protobench.infrastructure import simulator_net as net

    sim = simulate({"values": {"reading": 42}})
    factory = udp_server if mode == "udp" else tcp_server
    kind = socket.SOCK_DGRAM if mode == "udp" else socket.SOCK_STREAM
    request = b"Q\x01"
    reply = b"Q\x00*{\r"
    with factory(sim.device) as server, socket.socket(socket.AF_INET, kind) as peer:
        peer.settimeout(2)
        peer.connect(("127.0.0.1", server.port))
        peer.sendall(request)
        with monkeypatch.context() as patch:
            if mode == "tcp-partial":
                send = socket.socket.send

                def short_write(sock: socket.socket, data: bytes) -> int:
                    return send(sock, data[:1])

                patch.setattr(socket.socket, "send", short_write)
            else:

                def blocked(
                    readers: list[socket.socket],
                    writers: list[socket.socket],
                    errors: list[socket.socket],
                    timeout: float,
                ) -> tuple[list[socket.socket], list[socket.socket], list[socket.socket]]:
                    if writers:
                        return [], [], []
                    return select.select(readers, writers, errors, timeout)

                patch.setattr(net, "select", SimpleNamespace(select=blocked))
            assert server.poll(1)
            assert sim.device.frames_sent == 1
        if mode == "tcp-partial":
            assert peer.recv(1) == reply[:1]
        sim.device.reset()
        assert not server.poll()
        assert not select.select([peer], [], [], 0)[0]
        peer.sendall(request)
        assert server.poll(1)
        if mode == "udp":
            assert peer.recv(10) == reply
        else:
            with peer.makefile("rb") as reader:
                assert reader.read(len(reply)) == reply


def test_reset_during_write_wait_invalidates_staged_output(monkeypatch: pytest.MonkeyPatch) -> None:
    import select
    from types import SimpleNamespace
    from protobench.infrastructure import simulator_net as net

    sim = simulate({"values": {"reading": 42}})

    def reset_on_write(
        readers: list[socket.socket],
        writers: list[socket.socket],
        errors: list[socket.socket],
        timeout: float,
    ) -> tuple[list[socket.socket], list[socket.socket], list[socket.socket]]:
        if writers:
            sim.device.reset()
        return select.select(readers, writers, errors, timeout)

    with udp_server(sim.device) as server, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as peer:
        peer.settimeout(2)
        peer.connect(("127.0.0.1", server.port))
        peer.sendall(b"Q\x01")
        with monkeypatch.context() as patch:
            patch.setattr(net, "select", SimpleNamespace(select=reset_on_write))
            assert server.poll(1)
        assert sim.device.consumed_count == 0
        assert not select.select([peer], [], [], 0)[0]
        peer.sendall(b"Q\x01")
        assert server.poll(1)
        assert peer.recv(10) == b"Q\x00*{\r"
