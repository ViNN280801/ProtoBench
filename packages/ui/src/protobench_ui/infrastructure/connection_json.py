"""Portable profile and alias codecs. Field descriptors also publish the JSON schemas."""

from __future__ import annotations

import base64
import json
import re
from dataclasses import asdict, fields
from typing import Any, cast

from protobench_ui.application.connection_profiles import (
    MAX_DELAY,
    MAX_IMAGE_BYTES,
    ChannelDraft,
    ChannelSettings,
    ConnectionProfile,
    Retry,
)
from protobench_ui.application.devices.aliases import (
    MAX_ALIAS,
    ERROR_ID,
    AliasError,
    MAX_RECORDS,
    AliasRecord,
    AliasRegistry,
    Fingerprint,
    default_id,
)
from protobench_ui.application.settings.keys import check_stored_text
from protobench_ui.application.connection_profiles import ImportIssue
import protobench_transports.ethernet_settings as ethernet
import protobench_transports.network as net
import protobench_transports.serial_settings as ser
import protobench_transports.usb_settings as usb
from protobench_transports.devices import TIER_ORDER, ChannelKind, DeviceKey, clean_text
from protobench_storage.connection_tree import (
    ID_PATTERN,
    Tree,
    items,
    mapping,
    parse,
    render,
)

type Record = ChannelSettings | net.TlsSettings | Retry
_KINDS: dict[ChannelKind, type[Record]] = {
    ChannelKind.SERIAL: ser.SerialSettings,
    ChannelKind.TCP_CLIENT: net.TcpSettings,
    ChannelKind.TCP_SERVER: net.TcpSettings,
    ChannelKind.UDP: net.UdpSettings,
    ChannelKind.USB: usb.UsbSettings,
    ChannelKind.HID: usb.HidSettings,
    ChannelKind.ETHERNET: ethernet.EthernetSettings,
}
_VERSION = r"^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$"


def _obj(props: Tree, *optional: str) -> Tree:
    return {
        "type": "object",
        "properties": props,
        "required": [k for k in props if k not in optional],
        "additionalProperties": True,
        "propertyNames": {"pattern": "^[A-Za-z_][A-Za-z0-9_-]*$"},
    }


def _text(limit: int, minimum: int = 0) -> Tree:
    return {"type": "string", "maxLength": limit, "minLength": minimum}


def _int(low: int, high: int) -> Tree:
    return {"type": "integer", "minimum": low, "maximum": high}


def _header(kind: str) -> Tree:
    return {
        "format": {"const": f"protobench.{kind}"},
        "format_version": {"const": 1},
        "app": _obj({"version": {"type": "string", "pattern": _VERSION, "maxLength": 64}}),
    }


_FIELDS: Tree = {
    "baudrate": _int(1, ser.MAX_BAUDRATE),
    "data_bits": _int(5, 8),
    "parity": {"enum": ser.PARITIES},
    "stop_bits": {"enum": ser.STOP_BITS},
    "flow_control": {"enum": ser.FLOW_CONTROLS},
    "write_timeout_ms": _int(1, ser.MAX_TIMEOUT_MS),
    "break_duration_ms": _int(1, ser.MAX_TIMEOUT_MS),
    "rx_buffer_size": _int(1, ser.MAX_BUFFER_SIZE),
    "tx_buffer_size": _int(1, ser.MAX_BUFFER_SIZE),
    "xon_byte": _int(0, 255),
    "xoff_byte": _int(0, 255),
    "role": {"enum": net.TCP_ROLES},
    "send_target": {"enum": net.TCP_SEND_TARGETS},
    "verify": {"enum": net.TLS_VERIFY_MODES},
    "ca_source": {"enum": net.TLS_CA_SOURCES},
    "client_auth": {"enum": net.TLS_CLIENT_AUTH},
    "port": _int(1, net.MAX_PORT),
    "bind_port": _int(0, net.MAX_PORT),
    "local_port": _int(0, net.MAX_PORT),
    "remote_port": _int(1, net.MAX_PORT),
    "connect_timeout_ms": _int(100, net.MAX_TIMEOUT_MS),
    "backlog": _int(1, net.MAX_BACKLOG),
    "max_clients": _int(1, net.MAX_CLIENTS),
    "client_buffer_bytes": _int(1024, net.MAX_BUFFER),
    "keepalive_idle_s": _int(1, net.MAX_KEEPALIVE_S),
    "keepalive_interval_s": _int(1, net.MAX_KEEPALIVE_S),
    "keepalive_count": _int(1, net.MAX_KEEPALIVE_COUNT),
    "recv_buffer": _int(0, net.MAX_BUFFER),
    "send_buffer": _int(0, net.MAX_BUFFER),
    "linger_s": _int(0, net.MAX_LINGER_S),
    "multicast_ttl": _int(0, net.MAX_MULTICAST_TTL),
    "multicast_groups": {
        "type": "array",
        "items": _text(net.MAX_HOST_LENGTH),
        "maxItems": net.MAX_MULTICAST_GROUPS,
        "uniqueItems": True,
    },
    "max_datagram": _int(1, net.MAX_DATAGRAM),
    "initial_ms": _int(1, MAX_DELAY),
    "maximum_ms": _int(1, MAX_DELAY),
}


def _usb_field(name: str) -> Tree:
    if name == "transfer":
        return {"enum": usb.TRANSFER_TYPES}
    if name == "report":
        return {"enum": usb.REPORT_TYPES}
    if name == "detach":
        return {"type": "boolean"}
    return _int(*(usb.USB_LIMITS | usb.HID_LIMITS)[name])


def _descriptor(default: Record) -> Tree:
    props: Tree = {}
    for field in fields(default):
        name = field.name
        value = getattr(default, name)
        if isinstance(default, (usb.UsbSettings, usb.HidSettings)):
            props[name] = _usb_field(name)
        elif isinstance(default, ethernet.EthernetSettings) and name in ethernet.LIMITS:
            props[name] = _int(*ethernet.LIMITS[name])
        elif isinstance(default, ethernet.EthernetSettings) and name in ethernet.TEXT:
            props[name] = _text(ethernet.TEXT[name])
        elif name == "port" and isinstance(default, ser.SerialSettings):
            props[name] = _text(512)
        elif name == "tls":
            props[name] = _descriptor(net.TlsSettings())
        elif name in _FIELDS:
            props[name] = _FIELDS[name]
        elif isinstance(value, bool):
            props[name] = {"type": "boolean"}
        elif isinstance(value, str):
            props[name] = _text(
                net.MAX_PATH_LENGTH if name.endswith("_path") else net.MAX_HOST_LENGTH
            )
        else:
            props[name] = _int(0, net.MAX_TIMEOUT_MS)
    return _obj(props, "inter_byte_timeout_ms")


_DEVICE = _obj({"tier": {"enum": TIER_ORDER}, "value": _text(512, 1)})
_ALIAS: Tree = {
    "kind": {"enum": [k.value for k in ChannelKind]},
    "key": _DEVICE,
    "alias": _text(MAX_ALIAS, 1),
    "fingerprint": _obj({f.name: _text(256) for f in fields(Fingerprint)}),
    "first_seen": _int(0, 2**40 - 1),
    "last_seen": _int(0, 2**40 - 1),
}
_ALIAS_FILE = _obj(
    {
        **_header("aliases"),
        "aliases": {
            "type": "array",
            "maxItems": MAX_RECORDS,
            "items": _obj({"id": {"type": "string", "pattern": ID_PATTERN}, **_ALIAS}),
        },
    }
)
_PROTOCOL = _obj(_header("protocol"))
_PROTOCOL["additionalProperties"] = True


def _draft_shape(kind: ChannelKind) -> Tree:
    settings = _descriptor(_KINDS[kind]())
    if kind in (ChannelKind.TCP_CLIENT, ChannelKind.TCP_SERVER):
        mapping(settings["properties"])["role"] = {
            "const": "client" if kind == ChannelKind.TCP_CLIENT else "server"
        }
    return {
        "kind": {"const": kind.value},
        "settings": settings,
        "reconnect": _descriptor(Retry()),
        "device": _DEVICE,
    }


def _profile_shape(kind: ChannelKind) -> Tree:
    return _obj(
        {
            **_header("profile"),
            "name": _text(120, 1),
            **_draft_shape(kind),
            "alias": _obj(_ALIAS),
            "protocol": _PROTOCOL,
            "image_png": {
                **_text(4 * ((MAX_IMAGE_BYTES + 2) // 3), 1),
                "contentEncoding": "base64",
                "contentMediaType": "image/png",
            },
        },
        "image_png",
        "alias",
        "protocol",
        "device",
    )


def schema_text(kind: str) -> str:
    root: Tree = {"$schema": "https://json-schema.org/draft/2020-12/schema"}
    if kind == "aliases":
        root.update(_ALIAS_FILE)
    else:
        root["oneOf"] = [_profile_shape(k) for k in _KINDS]
    return json.dumps(root, indent=2, ensure_ascii=False) + "\n"


def _check(value: object, field: Tree, path: str) -> None:
    if "const" in field:
        if (type(value), value) != (type(field["const"]), field["const"]):
            raise ValueError(path)
    elif "enum" in field:
        if value not in cast(tuple[str, ...], field["enum"]):
            raise ValueError(path)
    elif field["type"] == "object":
        _object(mapping(value, path), field, path)
    elif field["type"] == "array":
        _array(items(value, path), field, path)
    elif field["type"] == "integer":
        if type(value) is not int or not cast(int, field["minimum"]) <= value <= cast(
            int, field["maximum"]
        ):
            raise ValueError(path)
    elif field["type"] == "boolean":
        if not isinstance(value, bool):
            raise ValueError(path)
    else:
        _string(value, field, path)


def _array(values: list[object], field: Tree, path: str) -> None:
    if len(values) > cast(int, field["maxItems"]):
        raise ValueError(path)
    for i, child in enumerate(values):
        _check(child, mapping(field["items"]), f"{path}[{i}]")


def _string(value: object, field: Tree, path: str) -> None:
    if not isinstance(value, str) or not cast(int, field.get("minLength", 0)) <= len(value) <= cast(
        int, field.get("maxLength", 512)
    ):
        raise ValueError(path)
    if "pattern" in field and not re.fullmatch(str(field["pattern"]), value):
        raise ValueError(path)
    if clean_text(value, len(value)) != value or "\ufeff" in value:
        raise ValueError(path)


def _object(obj: Tree, field: Tree, path: str) -> None:
    props = mapping(field["properties"])
    if "format_version" in props:
        _check_version(obj, path)
    for key in cast(list[str], field["required"]):
        if key not in obj:
            raise ValueError(f"{path}.{key}")
    for key, value in obj.items():
        if key in props:
            _check(value, mapping(props[key]), f"{path}.{key}")


def _extract(obj: Tree, shape: Tree, *, skip: tuple[str, ...] = ()) -> str:
    """Keep unknown fields on their owner only, never in dataclass constructor arguments."""
    extras: Tree = {}

    def visit(node: Tree, field: Tree, path: str) -> None:
        props = mapping(field["properties"])
        for key in tuple(node):
            if not path and key in skip:
                # An embedded hint has no list identity. Its optional vendor "id"
                # belongs to the profile only and must never shadow an alias list ID.
                if key == "alias" and "id" in mapping(node[key]):
                    extras["alias.id"] = mapping(node[key]).pop("id")
                continue
            full = path + "." + key if path else key
            if key not in props:
                extras[full] = node.pop(key)
            elif mapping(props[key]).get("type") == "object":
                visit(mapping(node[key]), mapping(props[key]), full)

    visit(obj, shape, "")
    return render(extras).decode() if extras else ""


def _restore(obj: Tree, text: str) -> Tree:
    if text:
        for path, value in mapping(json.loads(text)).items():
            node = obj
            parts = path.split(".")
            for key in parts[:-1]:
                if key not in node:
                    break
                node = mapping(node[key])
            else:
                if parts[-1] in node:
                    raise ValueError("extension collision")
                node[parts[-1]] = value
    return obj


def _alias_tree(record: AliasRecord) -> Tree:
    obj = asdict(record)
    obj.pop("extras")
    obj.pop("entry_id")
    return _restore(obj, record.extras)


def _check_version(obj: Tree, path: str) -> None:
    version = obj.get("format_version")
    if type(version) is not int or version < 0:
        raise ValueError(path + ".format_version")
    if version > 1:
        app = obj.get("app")
        writer = cast(Tree, app).get("version") if isinstance(app, dict) else None
        if isinstance(writer, str) and len(writer) <= 64 and re.fullmatch(_VERSION, writer):
            raise ImportIssue(path + ".format_version", 1, writer)
        raise ValueError(path + ".format_version")


def _migrate(obj: Tree, kind: str) -> bool:
    _check_version(obj, "$")
    if obj.get("format_version") != 0:
        return False
    if kind == "profile":
        settings = mapping(obj.get("settings"), "$.settings")
        obj.setdefault(
            "reconnect", asdict(Retry(enabled=cast(bool, settings.get("auto_reconnect", False))))
        )
    else:
        records = items(obj.get("aliases"), "$.aliases")
        if len(records) > MAX_RECORDS:
            raise ValueError("$.aliases")
        for i, item in enumerate(records):
            path = f"$.aliases[{i}]"
            record = mapping(item, path)
            if "id" in record:
                raise ValueError(path + ".id")
            _check(record, _obj(_ALIAS), path)
            key = mapping(record["key"])
            record["id"] = default_id(str(record["kind"]), str(key["tier"]), str(key["value"]))
    obj["format_version"] = 1
    return True


def _alias(value: object, *, standalone: bool = False, migrated: bool = False) -> AliasRecord:
    obj = dict(mapping(value))
    entry_id = str(obj.pop("id")) if standalone else ""
    extras = _extract(obj, _obj(_ALIAS))
    kind = ChannelKind(str(obj.pop("kind")))
    key = DeviceKey(**cast(dict[str, Any], obj.pop("key")))
    return AliasRecord(
        kind=kind,
        key=key,
        entry_id="" if migrated else entry_id,
        fingerprint=Fingerprint(**cast(dict[str, str], obj.pop("fingerprint"))),
        extras=extras,
        **cast(dict[str, Any], obj),
    )


def _header_value(kind: str, version: str) -> Tree:
    return {"format": f"protobench.{kind}", "format_version": 1, "app": {"version": version}}


def encode_aliases(registry: AliasRegistry, version: str) -> bytes:
    return render(
        _restore(
            {
                **_header_value("aliases", version),
                "aliases": [{"id": r.portable_id, **_alias_tree(r)} for r in registry.records()],
            },
            registry.extras,
        )
    )


def decode_aliases(data: bytes) -> tuple[AliasRegistry, bool]:
    obj = parse(data)
    migrated = _migrate(obj, "aliases")
    _check(obj, _ALIAS_FILE, "$")
    registry = AliasRegistry(extras=_extract(obj, _ALIAS_FILE))
    ids: set[str] = set()
    for item in items(obj["aliases"]):
        record = _alias(item, standalone=True, migrated=migrated)
        if record.portable_id in ids:
            raise AliasError(ERROR_ID)
        ids.add(record.portable_id)
        if registry.get(record.kind, record.key):
            raise ValueError("duplicate alias key")
        registry = registry.with_record(record.kind, record.key, record)
    return registry, migrated


def protocol_tree(data: bytes) -> Tree:
    obj = parse(data)
    _check(obj, _PROTOCOL, "$")
    return obj


def draft_tree(draft: ChannelDraft) -> Tree:
    tree: Tree = {
        "kind": draft.kind.value,
        "settings": {k: v for k, v in asdict(draft.settings).items() if v is not None},
        "reconnect": asdict(draft.retry),
    }
    if draft.device:
        tree["device"] = asdict(draft.device)
    return tree


def _channel_kind(obj: Tree) -> ChannelKind:
    for kind in _KINDS:
        if kind.value == obj.get("kind"):
            return kind
    raise ValueError("$.kind")


def decode_draft(obj: Tree, *, profile: bool = False) -> ChannelDraft:
    kind = _channel_kind(obj)
    if not profile:
        shape = _obj(_draft_shape(kind), "device")
        _check(obj, shape, "$")
        _extract(obj, shape)
    raw = dict(cast(dict[str, Any], obj["settings"]))
    settings: ChannelSettings
    retry = Retry(**cast(dict[str, Any], obj["reconnect"]))
    if kind == ChannelKind.SERIAL:
        settings = ser.SerialSettings(**raw)
        check_stored_text(settings.port)
    elif kind == ChannelKind.USB:
        settings = usb.UsbSettings(**raw)
    elif kind == ChannelKind.HID:
        settings = usb.HidSettings(**raw)
    elif kind == ChannelKind.ETHERNET:
        settings = ethernet.EthernetSettings(**raw)
    elif kind == ChannelKind.UDP:
        raw["multicast_groups"] = tuple(raw["multicast_groups"])
        settings = net.UdpSettings(**raw)
    else:
        raw["tls"] = net.TlsSettings(**raw["tls"])
        settings = net.TcpSettings(**raw)
        if settings.auto_reconnect != retry.enabled:
            raise ValueError("reconnect")
        for value in (settings.tls.ca_path, settings.tls.key_path, settings.tls.cert_path):
            check_stored_text(value)
    device = DeviceKey(**cast(dict[str, Any], obj["device"])) if "device" in obj else None
    draft = ChannelDraft(settings, retry, device)
    draft.check_identity()
    return draft


def encode_profile(profile: ConnectionProfile, version: str) -> bytes:
    tree: Tree = {
        **_header_value("profile", version),
        "name": profile.name,
        **draft_tree(profile.channel),
    }
    if profile.alias:
        tree["alias"] = _alias_tree(profile.alias)
    if profile.protocol is not None:
        tree["protocol"] = protocol_tree(profile.protocol)
    if profile.image_png is not None:
        tree["image_png"] = base64.b64encode(profile.image_png).decode("ascii")
    return render(_restore(tree, profile.extras))


def _image(obj: Tree) -> bytes | None:
    if "image_png" not in obj:
        return None
    value = cast(str, obj["image_png"])
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError as exc:
        raise ValueError("$.image_png") from exc
    if base64.b64encode(raw).decode("ascii") != value:
        raise ValueError("$.image_png")
    return raw


def decode_profile(data: bytes) -> tuple[ConnectionProfile, bool]:
    obj = parse(data)
    migrated = _migrate(obj, "profile")
    kind = _channel_kind(obj)
    shape = _profile_shape(kind)
    _check(obj, shape, "$")
    extras = _extract(obj, shape, skip=("alias", "protocol"))
    draft = decode_draft(obj, profile=True)
    alias = _alias(obj["alias"]) if "alias" in obj else None
    protocol = render(mapping(obj["protocol"])) if "protocol" in obj else None
    profile = ConnectionProfile(str(obj["name"]), draft, alias, protocol, extras, _image(obj))
    return profile, migrated


def from_hint(hint: dict[str, Any]) -> ChannelDraft:
    """Expand a validated protocol hint with the profile codec's channel defaults."""
    kind = _channel_kind(hint)
    data = asdict(_KINDS[kind]())
    supplied = dict(cast(dict[str, Any], hint["settings"]))
    if kind in (ChannelKind.TCP_CLIENT, ChannelKind.TCP_SERVER):
        data["role"] = kind.value.removeprefix("tcp_")
        data["tls"].update(supplied.pop("tls", {}))
    data.update(supplied)
    settings = {k: v for k, v in data.items() if v is not None}
    if kind == ChannelKind.UDP:
        settings["multicast_groups"] = list(settings["multicast_groups"])
    return decode_draft(
        {
            "kind": kind.value,
            "settings": settings,
            "reconnect": asdict(Retry(enabled=data.get("auto_reconnect", False))),
        }
    )
