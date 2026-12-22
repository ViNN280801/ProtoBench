"""Scope, inheritance and block identity across both directions."""

from dataclasses import replace
from typing import Any

import pytest

from protobench.domain.devices import ChannelKind
from protobench.domain.model.layout import (
    Code,
    Const,
    Field,
    Insert,
    Length,
    Move,
    Operation,
    Payload,
    Remove,
    Set,
    SpanRange,
)
from protobench.domain.model.protocol import (
    Command,
    Group,
    Overrides,
    Protocol,
    Receive,
    Settings,
    Timing,
    Variant,
)
from protobench.domain.model.rules import SetByte
from protobench.domain.resolve.resolver import resolve

BASE = Protocol(
    blocks=(Code("cmd"), Payload("data")),
    commands=(
        Command(
            "c",
            b"x",
            group="g",
            payload=(Const("item", b"1"),),
            response=(Field("reply", "bytes", size=2),),
            overrides=Overrides(rules=(SetByte("cmdrule", 0, 2),)),
        ),
    ),
    groups=(
        Group(
            "g",
            Overrides(settings=Settings(timing=Timing(retries=1)), layout=(Move("move", "data"),)),
        ),
    ),
    settings=Settings(timing=Timing(after_ms=15)),
    rules=(SetByte("base", 0, 1),),
    variants=(
        Variant(
            "text",
            (ChannelKind.SERIAL,),
            Overrides(
                layout=(Set("code", "cmd", (("representation", "hex_upper"),)),),
                response_layout=(Set("code", "reply", (("representation", "hex_upper"),)),),
                settings=Settings(receive=Receive(mode="terminator", terminator=b"\r")),
            ),
        ),
    ),
)


def test_resolution_preserves_per_leaf_origins_and_expands_payload() -> None:
    patch = Overrides(
        settings=Settings(timing=Timing(retries=0)),
        disable_rules=("base",),
        layout=(Insert("insert", Const("head", b"!")),),
    )
    result = resolve(BASE, "c", patch, channel=ChannelKind.SERIAL)
    assert not result.issues
    assert result.settings.timing.retries == 0
    assert result.settings.timing.after_ms == 15
    assert result.provenance["timing.after_ms"] == "protocol"
    assert result.provenance["timing.retries"] == "send"
    assert result.provenance["receive.mode"] == "variant"
    assert result.provenance["layout.cmd.representation"] == "variant"
    assert result.response == (Field("reply", "bytes", size=2, representation="hex_upper"),)
    assert [r.id for r in result.rules] == ["cmdrule"]
    assert [b.id for b in result.blocks] == ["head", "item", "cmd"]
    assert result.spans["data"] == (1, 2)
    assert resolve(BASE, "c", variant="text").settings.receive.terminator == b"\r"
    assert BASE.blocks == (Code("cmd"), Payload("data"))


@pytest.mark.parametrize(
    "change",
    [
        {"variants": ()},
        {"variants": (BASE.variants or ()) * 2},
        {"variants": (Variant("x", (ChannelKind.HID,)),)},
        {"groups": ()},
        {"commands": ()},
        {"blocks": (Code("cmd"), Payload("data"), Const("item", b"1"))},
        {"blocks": (Code("cmd"), Payload("data"), Payload("other"))},
        {"blocks": (*BASE.blocks, Length("n", SpanRange("item", "none"), 1))},
    ],
)
def test_incomplete_resolution_is_blocked(change: dict[str, Any]) -> None:
    assert resolve(replace(BASE, **change), "c", channel=ChannelKind.SERIAL).issues


@pytest.mark.parametrize(
    "operation",
    [
        Set("change", "cmd", (("id", "other"),)),
        Set("change", "cmd", (("bad", 1),)),
        Move("cycle", "cmd", "cmd"),
        Move("missing", "other"),
        Remove("missing", "other"),
        Insert("duplicate", Code("cmd")),
        Insert("anchor", Code("second"), "other"),
    ],
)
def test_bad_patch_leaves_repairable_layout(operation: Operation) -> None:
    got = resolve(BASE, "c", Overrides(layout=(operation,)), variant="text")
    assert got.issues and got.issues[0].path
    assert got.blocks == resolve(BASE, "c", variant="text").blocks


def test_disabled_not_in_ranges_and_invalid_drafts_keep_issues() -> None:
    for patch in (
        Overrides(layout=(Set("x", "cmd", (("enabled", 1),)),)),
        Overrides(layout=(Set("x", "cmd", (("enabled", True), ("enabled", False))),)),
        Overrides(layout=(Move("same", "cmd"), Move("same", "data"))),
        Overrides(disable_rules=("unknown",)),
        Overrides(detached_layout=(Code("broken id"),)),
    ):
        assert resolve(BASE, "c", patch, variant="text").issues


def test_all_conditional_responses_patched() -> None:
    cmd = replace(
        BASE.commands[0],
        response=None,
        alternatives=((Field("reply", "u16"),), (Field("reply", "u8", optional=True),)),
    )
    resolved = resolve(replace(BASE, commands=(cmd,)), "c", variant="text")
    assert not resolved.issues
    assert resolved.alternatives == (
        (Field("reply", "u16", representation="hex_upper"),),
        (Field("reply", "u8", optional=True, representation="hex_upper"),),
    )
