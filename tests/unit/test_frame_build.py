"""Frame examples from architecture 3.6 and protocol format v1 section 4.

CRC bytes follow Modbus over Serial Line V1.02, section 6.2.2, low byte first.
"""

from dataclasses import replace

import pytest

from protobench.domain.frame.builder import build
from protobench.domain.model.layout import (
    Address,
    Checksum,
    Code,
    Const,
    Field,
    Length,
    Payload,
    SpanRange,
)
from protobench.domain.model.protocol import Command, Escaping, Overrides, Protocol, Settings
from protobench.domain.model.rules import SetByte
from protobench.domain.resolve.resolver import resolve

PROTOCOL = Protocol(
    blocks=(
        Const("prefix", b"\x02"),
        Address("address", "u8", value=1),
        Code("cmd"),
        Length("length", SpanRange("data", "data"), 1),
        Payload("data"),
        Checksum("crc", SpanRange("address", "data"), "CRC-16/MODBUS", byte_order="little"),
        Const("suffix", b"\x03"),
    ),
    commands=(
        Command("A", b"\x10", payload=(Field("wl", "u16", value=540),)),
        Command("B", b"\x20"),
    ),
)


@pytest.mark.parametrize(
    ("command", "rules", "expected"),
    [
        ("A", (), "02 01 10 02 02 1C BC 69 03"),
        ("A", (SetByte("end", -1, 0x16),), "02 01 10 02 02 1C BC 69 16"),
        ("B", (), "02 01 20 00 39 C0 03"),
        ("B", (SetByte("start", 0, 0x5B),), "5B 01 20 00 39 C0 03"),
        ("B", (SetByte("addr", 1, 127),), "02 7F 20 00 59 D8 03"),
        ("B", (SetByte("addr", 1, 127, stage="framed"),), "02 7F 20 00 39 C0 03"),
    ],
)
def test_modbus_frames(command: str, rules: tuple[SetByte, ...], expected: str) -> None:
    resolved = resolve(PROTOCOL, command, Overrides(rules=rules))
    traced = build(resolved, trace=True)
    plain = build(resolved)
    assert not traced.issues and not plain.issues
    assert plain.wire == traced.wire == traced.logical == bytes.fromhex(expected)
    assert not plain.origins and not plain.stages
    assert len(traced.origins) == len(traced.wire)
    assert len(traced.stages) == 8
    if rules:
        assert traced.origins[rules[0].index].rule == rules[0].id


def test_custom_stuffing_leaves_delimiters_alone() -> None:
    settings = Settings(escaping=Escaping(True, "custom", escape=125, set=b"\x02\x03}", xor=32))
    result = build(resolve(replace(PROTOCOL, settings=settings), "A"), trace=True)
    assert result.wire == bytes.fromhex("02 01 10 7D 22 7D 22 1C BC 69 03")
    assert result.logical == bytes.fromhex("02 01 10 02 02 1C BC 69 03")
    assert [i for i, o in enumerate(result.origins) if o.added] == [3, 5]
