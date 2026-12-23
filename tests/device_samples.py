"""Synthetic instruments shared by the device-file and virtual-link suites."""

from protobench import lazy
from protobench.domain.devices import ChannelKind
from protobench.domain.formats.descriptors import Tree
from protobench.infrastructure.formats import Codec
from protobench.infrastructure.formats.device import DeviceCodec, Simulation

codec = DeviceCodec(lazy.load)
protocols = Codec(lazy.load)


def protocol() -> Tree:
    code = {"id": "cmd", "kind": "code"}
    return {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "1.0.0.0"},
        "protocol": {"id": "meter", "name": "Meter"},
        "defaults": {"layout": {"blocks": [code, {"id": "args", "kind": "payload"}]}},
        "commands": [
            {
                "id": "read",
                "name": "Read",
                "code": "51",
                "params": [{"id": "n", "type": "u8", "default": 1}],
                "payload": [{"id": "number", "kind": "field", "param": "n", "type": "u8"}],
                "response": {
                    "match": {"mode": "echo"},
                    "layout": {
                        "blocks": [
                            code,
                            {"id": "reading", "kind": "field", "type": "u16"},
                            {
                                "id": "check",
                                "kind": "checksum",
                                "algorithm": "XOR",
                                "range": {"from": "cmd", "to": "reading"},
                            },
                            {"id": "suffix", "kind": "const", "bytes": "0D"},
                        ]
                    },
                },
            }
        ],
    }


def scenario(*rules: Tree, **options: object) -> Tree:
    return {
        "format": "protobench.device",
        "format_version": 1,
        "app": {"version": "1.0.0.0"},
        "protocol": "meter",
        "rules": [{"id": f"r{i}", "command": "read", **rule} for i, rule in enumerate(rules)],
        **options,
    }


def simulate(*rules: Tree, **options: object) -> Simulation:
    return codec.bind(
        codec.validate(scenario(*rules, **options)),
        protocols.validate(protocol()),
        ChannelKind.SERIAL,
    )
