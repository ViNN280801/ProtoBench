"""Hostile per-command override, byte rule and computed field boundaries."""

from __future__ import annotations

import pytest

from protobench.domain.frame.builder import build
from protobench.domain.model.layout import Const, Field
from protobench.domain.model.protocol import Command, Overrides, Protocol
from protobench.domain.model.rules import ByteRule, InsertBytes, RemoveBytes, SetByte
from protobench.domain.resolve.resolver import resolve


@pytest.mark.parametrize(
    "rule",
    [
        SetByte("huge", 2**60, value=1),
        SetByte("neg", -(2**60), value=1),
        SetByte("bool", True, value=1),
        SetByte("val", 0, value=300),
        SetByte("mask", 0, value=1, mask=-1),
        SetByte("stage", 0, value=1, stage="escape"),
        RemoveBytes("cnt0", 0, count=0),
        RemoveBytes("cntneg", 0, count=-3),
        InsertBytes("empty", 0, data=b""),
    ],
)
def test_hostile_byte_rules_fail_closed_without_wire(rule: ByteRule) -> None:
    proto = Protocol((Const("p", b"\x01\x02\x03"),), (Command("c"),))
    resolved = resolve(proto, "c", Overrides(rules=(rule,)))
    built = build(resolved)
    assert built.issues and built.wire == b""


def test_duplicate_rule_ids_and_bad_disable_fail_closed() -> None:
    r1 = SetByte("same", 0, value=1)
    proto = Protocol((Const("p", b"\x01\x02"),), (Command("c"),), rules=(r1,))
    r = resolve(proto, "c", Overrides(rules=(SetByte("same", 1, value=2),)))
    assert r.issues and build(r).wire == b""
    r2 = resolve(proto, "c", Overrides(disable_rules=("missing",)))
    assert r2.issues


@pytest.mark.parametrize(
    "expr",
    [
        "__import__('os').system('echo bad')",
        "open('/etc/passwd').read()",
        "2 ** 100000000",
        "frame[999999]",
        "crc('NO-SUCH', frame)",
        "missing + 1",
        "(" * 60 + "1" + ")" * 60,
    ],
)
def test_hostile_computed_fields_never_execute_or_escape(expr: str) -> None:
    proto = Protocol(
        (Const("p", b"\x01"), Field("f", "u8", expr=expr)),
        (Command("c"),),
    )
    built = build(resolve(proto, "c"), trace=True)
    assert built.issues and built.wire == b""
