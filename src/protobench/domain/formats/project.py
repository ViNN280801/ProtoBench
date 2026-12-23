"""Project validated, extension-free records onto the frame engine's immutable types."""

from __future__ import annotations

import re
from dataclasses import dataclass, fields
from typing import Any

from protobench.domain import checksums, expr
from protobench.domain.expr.nodes import Literal, Unary
from protobench.domain.devices import ChannelKind
from protobench.domain.formats.descriptors import HEX, Tree
from protobench.domain.formats.document import fail
from protobench.domain.model import layout as layout
from protobench.domain.model import protocol as p
from protobench.domain.model import rules as r
from protobench.domain.network import (
    TcpSettings,
    TlsSettings,
    UdpSettings,
    tcp_settings_error,
    udp_settings_error,
)
from protobench.domain.usb import UsbSettings, HidSettings
from protobench.domain.ethernet import EthernetSettings
from protobench.domain.serial import SerialSettings

_BLOCKS: dict[str, type[layout.Block]] = {
    cls.kind: cls
    for cls in (
        layout.Const,
        layout.Raw,
        layout.Code,
        layout.Payload,
        layout.Field,
        layout.Address,
        layout.Length,
        layout.Checksum,
        layout.Bits,
    )
}
_REPLY_FIELDS = {"offset", "after_marker", "token", "text_parse", "scale", "offset_value", "unit"}
_BYTE_FIELDS = {"bytes", "check", "check_input", "sync", "terminator", "start", "set"}


def literal(value: Any, kind: str, path: str) -> Any:
    if kind in ("bytes", "hex_text"):
        if not isinstance(value, str) or not re.fullmatch(HEX, value):
            fail(path)
        return bytes.fromhex(value)
    return value


def _properties(obj: Tree, path: str) -> Tree:
    props = {k: v for k, v in obj.items() if k not in _REPLY_FIELDS and k != "kind"}
    for name in _BYTE_FIELDS & props.keys():
        props["data" if name == "bytes" else name] = bytes.fromhex(props.pop(name))
    if "range" in props:
        span = props["range"]
        props["range"] = layout.SpanRange(span["from"], span["to"])
    if "value" in props:
        props["value"] = literal(props["value"], props.get("type", ""), path + ".value")
    if "text_format" in props:
        props["text_format"] = layout.TextFormat(**props["text_format"])
    if isinstance(props.get("size"), dict):
        props["size"] = layout.Size(**props["size"])
    if "fields" in props:
        props["fields"] = tuple(layout.BitField(**f) for f in props["fields"])
    if isinstance(props.get("algorithm"), dict):
        params = checksums.make_crc_params(**props["algorithm"])
        if isinstance(params, checksums.Rejected):
            fail(path + ".algorithm")
        props["algorithm"] = params
    return props


def settings(data: Tree) -> p.Settings:
    receive = data.get("receive", {})
    recv: Tree = {k: bytes.fromhex(v) if k in _BYTE_FIELDS else v for k, v in receive.items()}
    escaping = _properties(data.get("escaping", {}), "escaping")
    for key in ("escape", "xor"):
        if key in escaping:
            escaping[key] = int(escaping[key], 16)
    return p.Settings(
        data.get("byte_order"),
        data.get("encoding"),
        p.Timing(**data.get("timing", {})),
        p.Receive(**recv),
        p.Escaping(**escaping),
    )


def _rule(obj: Tree) -> r.ByteRule:
    common: Tree = {"id": obj["id"], "index": obj["index"], "stage": obj.get("stage", "logical")}
    if obj["op"] == "set":
        return r.SetByte(**common, value=int(obj["value"], 16), mask=int(obj.get("mask", "FF"), 16))
    if obj["op"] == "insert":
        return r.InsertBytes(**common, data=bytes.fromhex(obj["bytes"]))
    return r.RemoveBytes(**common, count=obj["count"])


def _parameter(obj: Tree, path: str) -> p.Parameter:
    data = {f.name: obj[f.name] for f in fields(p.Parameter) if f.name in obj}
    if "default" in data:
        data["default"] = literal(data["default"], data["type"], path + ".default")
    return p.Parameter(**data)


def _hint(hint: Tree) -> None:
    kind = hint["kind"]
    data = dict(hint["settings"])
    if kind == "usb":
        UsbSettings(**data)
    elif kind == "hid":
        HidSettings(**data)
    elif kind == "ethernet":
        EthernetSettings(**data)
    elif kind == "serial":
        SerialSettings(**data)
    elif kind == "udp":
        if "multicast_groups" in data:
            data["multicast_groups"] = tuple(data["multicast_groups"])
        if udp_settings_error(UdpSettings(**data)):
            raise ValueError
    elif kind.startswith("tcp_"):
        if data.setdefault("role", kind[4:]) != kind[4:]:
            raise ValueError
        if "tls" in data:
            data["tls"] = TlsSettings(**data["tls"])
        if tcp_settings_error(TcpSettings(**data)):
            raise ValueError


@dataclass(frozen=True, slots=True)
class Repeat(layout.Raw):
    """Static span only. Actual expansion requires a response decoding context."""

    blocks: tuple[layout.Block, ...]
    count: int | None


def literal_count(source: str, path: str) -> int | None:
    node = expr.parse(source).root
    if isinstance(node, Unary) and node.op in ("+", "-") and isinstance(node.operand, Literal):
        value = node.operand.value
        if type(value) is not int:
            fail(path)
        count = -value if node.op == "-" else value
    elif isinstance(node, Literal):
        if type(node.value) is not int:
            fail(path)
        count = node.value
    else:
        return None
    if not 0 <= count <= layout.MAX_FRAME:
        fail(path, "formats.limit")
    return count


@dataclass(frozen=True, slots=True)
class PositionedField(layout.Field):
    """A reply cursor instruction survives patching but needs the later decoder."""


@dataclass(frozen=True, slots=True)
class PositionedAddress(layout.Address):
    """Address with the same cursor semantics as a positioned reply field."""


class Projection:
    """A partial reply implementation must never silently discard decoding instructions."""

    def __init__(self) -> None:
        self.advanced = False

    def _block(self, obj: Tree, path: str, reply: bool) -> layout.Block:
        here = f"{path}[{obj['id']}]"
        kind = obj["kind"]
        if kind == "repeat" or obj.keys() & _REPLY_FIELDS:
            if not reply or "offset" in obj and "after_marker" in obj:
                fail(here)
            self.advanced = True
        if kind == "repeat":
            # Preserve span identity for static checks only. No engine snapshot
            # escapes when any response needs a later decoding capability.
            return Repeat(
                obj["id"],
                b"",
                self._blocks(obj["blocks"], here + ".blocks", True),
                literal_count(obj["count_expr"], here + ".count_expr"),
                enabled=obj.get("enabled", True),
                optional=obj.get("optional", False),
            )
        if reply and isinstance(obj.get("size"), dict):
            self.advanced = True
        cls = _BLOCKS[kind]
        if obj.keys() & {"offset", "after_marker", "token"}:
            cls = PositionedAddress if kind == "address" else PositionedField
        return cls(**_properties(obj, here))

    def _blocks(
        self, items: list[Tree], path: str, reply: bool = False
    ) -> tuple[layout.Block, ...]:
        return tuple(self._block(obj, path, reply) for obj in items)

    def _operation(self, obj: Tree, path: str, reply: bool) -> layout.Operation:
        key, target, after = obj["id"], obj["block"], obj.get("after")
        match obj["op"]:
            case "insert":
                return layout.Insert(key, self._block(target, path, reply), after)
            case "remove":
                return layout.Remove(key, target)
            case "move":
                return layout.Move(key, target, after)
            case _:
                pass
        props = obj["props"]
        if props.keys() & (_REPLY_FIELDS | {"blocks", "count_expr"}):
            fail(path, "frame.error.patch")
        properties = _properties(props, path)
        if reply and isinstance(properties.get("size"), layout.Size):
            self.advanced = True
        if "type" not in properties and isinstance(properties.get("value"), str):
            properties["value"] = layout.PatchLiteral(properties["value"])
        return layout.Set(key, target, tuple(properties.items()))

    def _overrides(self, obj: Tree, path: str) -> p.Overrides:
        patch = obj.get("overrides", {})
        detached = patch.get("detached_layout")
        return p.Overrides(
            settings(patch.get("settings", {})),
            None if detached is None else self._blocks(detached["blocks"], path),
            tuple(self._operation(o, path, False) for o in patch.get("layout", ())),
            tuple(self._operation(o, path, True) for o in patch.get("response_layout", ())),
            tuple(map(_rule, patch.get("rules", ()))),
            tuple(patch.get("disable_rules", ())),
        )

    def _command(self, obj: Tree) -> p.Command:
        path = f"commands[{obj['id']}]"
        response = obj.get("response", {})
        if response and ("layout" in response) == ("variants" in response):
            fail(path + ".response")
        if (
            response.get("match", {}).get("mode") in ("param", "fixed", "regex")
            or "variants" in response
            or "error_codes" in response
        ):
            self.advanced = True
        if not response and obj.get("overrides", {}).get("response_layout"):
            fail(path + ".overrides.response_layout", "frame.error.patch")
        return p.Command(
            obj["id"],
            bytes.fromhex(obj["code"]) if "code" in obj else None,
            self._blocks(obj.get("payload", []), path + ".payload"),
            obj.get("group"),
            tuple(_parameter(f, f"{path}.params[{f['id']}]") for f in obj.get("params", ())),
            self._overrides(obj, path),
            self._blocks(response["layout"]["blocks"], path + ".response.layout.blocks", True)
            if "layout" in response
            else None,
            tuple(
                self._blocks(v["layout"]["blocks"], path + ".response.variants", True)
                for v in response.get("variants", ())
            ),
        )

    def project(self, doc: Tree) -> p.Protocol:
        for channel in doc.get("channels", ()):
            try:
                _hint(channel)
            except ValueError:
                fail(f"channels[{channel['id']}].settings")
        base = doc["defaults"]
        info = doc["protocol"]
        variants = tuple(
            p.Variant(
                v["id"],
                tuple(map(ChannelKind, v["kinds"])),
                self._overrides(v, f"variants[{v['id']}]"),
            )
            for v in doc.get("variants", ())
        )
        return p.Protocol(
            self._blocks(base["layout"]["blocks"], "defaults.layout.blocks"),
            tuple(map(self._command, doc["commands"])),
            settings(base | info),
            tuple(map(_rule, base.get("rules", ()))),
            tuple(
                p.Group(g["id"], self._overrides(g, f"groups[{g['id']}]"))
                for g in doc.get("groups", ())
            ),
            variants or None,
            tuple(
                p.Table(t["id"], tuple(e["value"] for e in t["entries"]))
                for t in doc.get("tables", ())
            ),
        )
