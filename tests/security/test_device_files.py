"""Safety boundaries for untrusted device documents and their expansion."""

from pathlib import Path

import pytest

from device_samples import codec, protocol, protocols, scenario, simulate
from protobench.domain.devices import ChannelKind
from protobench.domain.simulator.device import MAX_FRAMES, MAX_IO
from protobench.domain.transport import Chunk
from protobench.infrastructure.connection_tree import MAX_BYTES
from protobench.infrastructure.formats import FormatError
from protobench.infrastructure.formats.files import Files


@pytest.mark.parametrize(
    ("fmt", "source"),
    [
        ("json", b'{"format":"protobench.device","format":"protobench.device"}'),
        ("json", b'{"rules":' + b"[" * 10000),
        ("json", b" " * (MAX_BYTES + 1)),
        ("yaml", b"rules: !!python/name:os.system"),
        ("yaml", b"rules: &a [*a]"),
        ("ini", b"[file]\nrules=@Variant(invalid)"),
        ("ini", b"[rules.x]\nid=1"),
    ],
    ids=["duplicate", "depth", "size", "tag", "alias", "variant", "id"],
)
def test_hostile_device_input(fmt: str, source: bytes) -> None:
    with pytest.raises(FormatError) as exc:
        codec.decode(source, fmt, source="demo")
    assert exc.value.problem.path and exc.value.problem.source == "demo"


def test_non_regular_input_is_never_a_device(tmp_path: Path) -> None:
    folder = tmp_path / "device.json"
    folder.mkdir()
    with pytest.raises(FormatError):
        Files(codec, "1.0.0.0").read(folder)


@pytest.mark.parametrize(
    "expr", ["__import__('os')", "open('data')", "2 ** 99999999", "counter()", "blk.reading[0]"]
)
def test_unsafe_or_unbound_expressions_cannot_create_a_device(expr: str) -> None:
    with pytest.raises(FormatError):
        simulate({"values_expr": {"reading": expr}})


def test_inert_extensions_cannot_override_a_known_response() -> None:
    sim = simulate({"fault": "silence", "script": "read_file()", "x-values": {"reading": 42}})
    sim.device.consume(b"Q\x01", 0)
    assert sim.device.produce(100, 0) is None


def test_limited_flood_is_atomic_even_on_a_nearly_full_queue() -> None:
    sim = simulate({"fault": "flood", "count": 2, "values": {"reading": 1}, "next_state": "done"})
    device = sim.device
    device.add_response(b"x", copies=MAX_FRAMES - 1)
    with pytest.raises(BufferError):
        device.consume(b"Q\x01", 0)
    for _ in range(MAX_FRAMES - 1):
        assert device.produce(1, 0) == Chunk(b"x")
    assert device.produce(1, 0) is None
    device.consume(b"Q\x01", 0)
    assert device.produce(10, 0) is not None
    assert device.produce(10, 0) is not None


def test_flood_expansion_cannot_exceed_the_byte_budget() -> None:
    p = protocol()
    width = MAX_IO // 256 + 1
    p["commands"][0]["response"]["layout"]["blocks"][1].update(type="bytes", size=width)
    device = codec.validate(
        scenario(
            {"fault": "flood", "count": 256, "values": {"reading": "00 " * (width - 1) + "00"}}
        )
    )
    with pytest.raises(FormatError, match="formats.limit"):
        codec.bind(device, protocols.validate(p), ChannelKind.SERIAL)


def test_wrong_document_kind_never_binds() -> None:
    p = protocols.validate(protocol())
    with pytest.raises(FormatError):
        codec.bind(p, p, ChannelKind.UDP)
