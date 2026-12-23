"""W20 simulator devices answering commands that use W23 matchers and layouts."""

from functools import partial
from typing import Any

import pytest

from protobench import lazy
from protobench.domain.devices import ChannelKind
from protobench.domain.receive import ResponsePlan
from protobench.domain.resolve.resolver import resolve
from protobench.domain.simulator import Scheduler
from protobench.infrastructure.formats import Codec
from protobench.infrastructure.formats.device import DeviceCodec
from protobench.infrastructure.receive_regex import compile_pattern

pytestmark = pytest.mark.unit

HEADER = {"format": "protobench.protocol", "format_version": 1, "app": {"version": "1.0.0.0"}}


def proto_tree(
    match: dict[str, Any],
    blocks: list[dict[str, Any]],
    variants: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    response: dict[str, Any] = {"match": match}
    if variants is not None:
        response["variants"] = variants
    else:
        response["layout"] = {"blocks": blocks}
    return {
        **HEADER,
        "protocol": {"id": "meter", "name": "Meter"},
        "defaults": {
            "layout": {
                "blocks": [{"id": "cmd", "kind": "code"}, {"id": "args", "kind": "payload"}]
            },
            "receive": {"mode": "none"},
        },
        "commands": [
            {
                "id": "read",
                "name": "Read",
                "code": "51",
                "params": [{"id": "chan", "type": "u8", "default": 1}],
                "payload": [{"id": "chan_in", "kind": "field", "type": "u8", "param": "chan"}],
                "response": response,
            }
        ],
    }


@pytest.mark.parametrize(
    ("match", "blocks"),
    [
        (
            {"mode": "fixed", "offset": 1, "bytes": "AA"},
            [
                {"id": "c", "kind": "code"},
                {"id": "mark", "kind": "const", "bytes": "AA"},
                {"id": "reading", "kind": "field", "type": "u16", "scale": 0.5},
            ],
        ),
        (
            {"mode": "param", "offset": 2, "param": "chan"},
            [
                {"id": "c", "kind": "code"},
                {"id": "st", "kind": "field", "type": "u8"},
                {"id": "ch", "kind": "field", "type": "u8"},
                {"id": "reading", "kind": "field", "type": "u16"},
            ],
        ),
        (
            {"mode": "regex", "pattern": "Q.", "timeout_ms": 50},
            [
                {"id": "c", "kind": "code"},
                {"id": "reading", "kind": "field", "type": "u8"},
            ],
        ),
    ],
)
def test_simulator_builds_and_verifies_advanced_replies(
    match: dict[str, Any], blocks: list[dict[str, Any]]
) -> None:
    protocols = Codec(lazy.load)
    devices = DeviceCodec(lazy.load)
    pdoc = protocols.validate(proto_tree(match, blocks))
    rule_values: dict[str, object] = {"reading": 40}
    if match["mode"] == "fixed":
        rule_values = {"reading": 40}
    elif match["mode"] == "param":
        rule_values = {"st": 7, "ch": 1, "reading": 40}
    ddoc = devices.validate(
        {
            "format": "protobench.device",
            "format_version": 1,
            "app": {"version": "1.0.0.0"},
            "protocol": "meter",
            "rules": [
                {"id": "r0", "command": "read", "params": {"chan": 1}, "values": rule_values}
            ],
        }
    )
    sim = devices.bind(ddoc, pdoc, ChannelKind.SERIAL)
    clock = Scheduler()
    backend = sim.loopback(clock)
    backend.open()
    try:
        assert backend.write(b"Q\x01", 1) == 2
        reply = backend.read(100, 0)
        assert reply is not None
        resolved = resolve(pdoc.protocol, "read", channel=ChannelKind.SERIAL)
        plan = ResponsePlan.for_command(
            resolved,
            params={"chan": 1},
            message=True,
            compiler=partial(compile_pattern, load=lazy.load),
        )
        frames = plan.create_framer(datagram=True).feed(reply.data, 1, complete=True)
        assert len(frames) == 1 and frames[0].matches and frames[0].problem is None
        vals = {v.id: v.value for v in frames[0].values if v.field}
        if match["mode"] == "fixed":
            assert vals["reading"] == 20.0
        elif match["mode"] == "param":
            assert vals["reading"] == 40 and vals["ch"] == 1
        else:
            assert vals["reading"] == 40
    finally:
        backend.close()


def test_simulator_binds_variant_response_by_assignments() -> None:
    variants = [
        {
            "id": "v1",
            "when": "unit == 1",
            "layout": {
                "blocks": [
                    {"id": "unit", "kind": "field", "type": "u8"},
                    {"id": "a", "kind": "field", "type": "u8"},
                ]
            },
        },
        {
            "id": "v2",
            "when": "unit > 1",
            "layout": {
                "blocks": [
                    {"id": "unit", "kind": "field", "type": "u8"},
                    {"id": "b", "kind": "field", "type": "u16"},
                ]
            },
        },
    ]
    protocols = Codec(lazy.load)
    devices = DeviceCodec(lazy.load)
    pdoc = protocols.validate(proto_tree({"mode": "next"}, [], variants))
    ddoc = devices.validate(
        {
            "format": "protobench.device",
            "format_version": 1,
            "app": {"version": "1.0.0.0"},
            "protocol": "meter",
            "rules": [
                {
                    "id": "r0",
                    "command": "read",
                    "params": {"chan": 1},
                    "values": {"unit": 2, "b": 4660},
                }
            ],
        }
    )
    sim = devices.bind(ddoc, pdoc, ChannelKind.SERIAL)
    clock = Scheduler()
    backend = sim.loopback(clock)
    backend.open()
    try:
        backend.write(b"Q\x01", 1)
        reply = backend.read(100, 0)
        assert reply is not None
        resolved = resolve(pdoc.protocol, "read")
        plan = ResponsePlan.for_command(resolved, params={"chan": 1}, message=True)
        frames = plan.create_framer(datagram=True).feed(reply.data, 1)
        assert len(frames) == 1 and frames[0].matches
        vals = {v.id: v.value for v in frames[0].values if v.field}
        assert vals == {"unit": 2, "b": 0x1234}
    finally:
        backend.close()
