"""The ordered protocol vocabulary. Object and list boundaries also drive INI.

A name with '?' is optional, a list of records uses '[Record]', and a scalar
map uses '{type}'. Named references keep recursive response layouts finite.
"""

from dataclasses import dataclass
from typing import Any, cast

from protobench_frames.checksums import names
from protobench_core import ChannelKind
from protobench_frames.expr.functions import ENCODINGS
from protobench_storage.document_header import (
    DEVICE_KIND as DEVICE_KIND,
    EXPERIMENT_KIND as EXPERIMENT_KIND,
    KIND as KIND,
    VERSION as VERSION,
    WRITER_PATTERN,
)
from protobench_storage.formats.aliases import ALIASES
from protobench_frames.model.layout import MAX_FRAME

type Tree = dict[str, Any]
KEY = r"^[A-Za-z_][A-Za-z0-9_-]*(?![\s\S])"
ID = r"^[A-Za-z0-9_-]{1,64}(?![\s\S])"
HEX = r"^(?:[0-9A-F]{2}(?: [0-9A-F]{2})*)?(?![\s\S])"
INT_MIN, INT_MAX = -(2**63), 2**64 - 1
DAY_LIMIT = 31622400000


@dataclass(frozen=True, slots=True)
class Member:
    name: str
    shape: str
    required: bool


@dataclass(frozen=True, slots=True)
class Record:
    name: str
    fields: tuple[Member, ...]


def _int(low: int, high: int) -> Tree:
    return {"type": "integer", "minimum": low, "maximum": high}


def _text(pattern: str, minimum: int = 0) -> Tree:
    return {"type": "string", "pattern": pattern, "minLength": minimum}


SCALARS: dict[str, Tree] = {
    "kind": {"const": KIND},
    "version": {"const": VERSION},
    "writer": _text(WRITER_PATTERN),
    "str": {"type": "string"},
    "bool": {"type": "boolean"},
    "id": _text(ID),
    "hex": _text(HEX),
    "data": _text(HEX, 2),
    "byte": _text(r"^[0-9A-F]{2}(?![\s\S])"),
    "int": _int(INT_MIN, INT_MAX),
    "uint": _int(0, INT_MAX),
    "number": {"type": "number"},
    "scalar": {"type": ["string", "number"]},
    "entry": {"type": ["integer", "string"]},
    "expr": {"type": "string", "minLength": 1, "maxLength": 1000},
    "ms": _int(1, DAY_LIMIT),
    "delay": _int(0, DAY_LIMIT),
    "retries": _int(0, 100),
    "positive": _int(1, MAX_FRAME),
    "count": _int(0, MAX_FRAME),
    "bits": _int(1, 64),
    "offset": _int(0, MAX_FRAME * 8 - 1),
    "length": {"enum": [1, 2, 4]},
    "encoding": {"enum": list(ENCODINGS)},
    "algorithm": {"enum": [*names(), *ALIASES]},
    "types": {
        "enum": [
            *(f"{s}{n}" for s in "ui" for n in range(8, 65, 8)),
            "f32",
            "f64",
            "bcd",
            "ascii",
            "text",
            "bytes",
            "hex_text",
        ]
    },
    "channel": {"enum": [k.value for k in ChannelKind]},
    "channels": {
        "type": "array",
        "items": {"$ref": "#/$defs/channel"},
        "uniqueItems": True,
        "minItems": 1,
    },
    "ids": {"type": "array", "items": {"$ref": "#/$defs/id"}, "uniqueItems": True},
    "strings": {"type": "array", "items": {"type": "string"}},
}
for key, choices in {
    "order": "big little",
    "direction": "request unsolicited",
    "await": "response none",
    "style": "decimal fixed hex_upper hex_lower",
    "sign": "binary hex_upper",
    "form": "binary hex_upper hex_lower",
    "wire": "binary decimal hex_upper hex_lower",
    "preset": "slip hdlc dle custom",
    "stage": "logical framed wire",
    "mode": "none terminator start_end fixed length idle regex",
    "parse": "int float",
    "source": "session",
    "rest": "rest",
}.items():
    SCALARS[key] = {"enum": choices.split()}

RECORDS: dict[str, Record] = {}
CHOICES: dict[str, tuple[str, dict[str, str]]] = {}
UNIONS = {
    "size": ("positive", "Size", "rest"),
    "bitSize": ("positive", "Size"),
    "method": ("algorithm", "CRC"),
    "codec": ("encoding", "wire"),
}


def _record(label: str, fields: str) -> None:
    specs: list[Member] = []
    for token in fields.split():
        name, _, shape = token.partition(":")
        key = name.rstrip("?")
        specs.append(Member(key, shape or key, not name.endswith("?")))
    RECORDS[label] = Record(label, tuple(specs))


def _choice(label: str, tag: str, base: str, cases: dict[str, str]) -> None:
    alternatives: dict[str, str] = {}
    for value, extra in cases.items():
        name = f"{label}_{value}"
        alternatives[value] = name
        SCALARS["is_" + value] = {"const": value}
        _record(name, base.replace("@", f"{tag}:is_{value}") + " " + extra)
    CHOICES[label] = (tag, alternatives)


_record(
    "Document",
    "format:kind format_version:version app:App protocol:Protocol defaults:Defaults "
    "groups?:[Group] commands:[Command] channels?:[Hint] variants?:[Variant] tables?:[Table] "
    "link?:Link keepalive?:Keepalive",
)
_record("App", "version:writer")
_record(
    "Protocol",
    "id name:str version?:str description?:str device?:str author?:str byte_order?:order encoding?",
)
_record(
    "Defaults", "layout:Layout escaping?:Escaping receive?:Receive timing?:Timing rules?:[Rule]"
)
_record("Group", "id name:str description?:str overrides?:Overrides")
_record(
    "Command",
    "id name:str group?:id description?:str code?:hex params?:[Parameter] "
    "payload?:[Block] example?:{scalar} response?:Response direction? await? overrides?:Overrides",
)
_record(
    "Parameter",
    "id type:types name?:str unit?:str default?:scalar min?:number max?:number table?:id",
)
_record("Table", "id name:str entries:[Entry]")
_record("Entry", "id name:str value:entry description?:str")
_record("Variant", "id kinds:channels overrides:Overrides")
_record(
    "Overrides",
    "settings?:Settings detached_layout?:Layout layout?:[Operation] "
    "response_layout?:[Operation] rules?:[Rule] disable_rules?:ids",
)
_record(
    "Settings", "timing?:Timing escaping?:Escaping receive?:Receive byte_order?:order encoding?"
)
_record(
    "Timing",
    "response_timeout_ms?:ms retries? min_interval_ms?:delay inter_byte_ms?:delay after_ms?:delay",
)
_record(
    "Receive",
    "mode? max_frame?:positive sync?:data terminator?:data start?:data size?:positive "
    "offset?:count byte_order?:order encoding?:wire width?:positive adjust?:int gap_ms?:ms "
    "pattern?:str timeout_ms?:ms",
)
_record("Escaping", "enabled?:bool preset? escape?:byte set?:hex xor?:byte range?:Range")
_record("Link", "timeout_ms:ms message?:id")
_record("Keepalive", "period_ms:ms command:id params?:{scalar} params_expr?:{expr}")
_record("Range", "from:id to:id")
_record("Size", "expr")
_record("Text", "style width?:positive precision?:count")
_record("CRC", "width:bits poly:uint init:uint refin:bool refout:bool xorout:uint")
_record("Layout", "blocks:[Block]")
_record("Response", "match:Match layout?:Layout variants?:[Reply] separator?:str error_codes?:id")
_record("Reply", "id when:expr layout:Layout")
_choice(
    "Match",
    "mode",
    "@",
    {
        "echo": "",
        "next": "",
        "fixed": "offset:count bytes:data",
        "param": "offset:count param:id",
        "regex": "pattern:str timeout_ms:ms",
    },
)
_choice(
    "Operation",
    "op",
    "id @",
    {
        "set": "block:id props:Props",
        "insert": "block:Block after?:id",
        "remove": "block:id",
        "move": "block:id after?:id",
    },
)
_choice(
    "Rule",
    "op",
    "id stage? @ index:int",
    {"set": "value:byte mask?:byte", "insert": "bytes:data", "remove": "count:positive"},
)
_SOURCE = "value?:scalar param?:id expr?"
_record("Bit", "id offset width:bits table?:id " + _SOURCE)
_REP = "representation?:sign "
_FIELD = (
    _REP + "type:types byte_order?:order size?:size encoding? table?:id text_format?:Text "
    "sign_magnitude?:bool reverse_bits?:bool "
    + _SOURCE
    + " offset?:count after_marker?:data token?:count text_parse?:parse scale?:number "
    "offset_value?:number unit?:str"
)
_choice(
    "Block",
    "kind",
    "id @ enabled?:bool optional?:bool",
    {
        "const": _REP + "bytes:hex",
        "raw": _REP + "bytes:hex",
        "field": _FIELD,
        "address": _FIELD + " source?",
        "code": _REP,
        "payload": _REP,
        "length": "range:Range size:length adjust?:int byte_order?:order "
        "encoding?:wire width?:positive",
        "checksum": "range:Range algorithm:method byte_order?:order form? "
        "input_word_reverse?:positive "
        "check?:data check_input?:hex",
        "bits": _REP + "size:bitSize byte_order?:order fields:[Bit]",
        "repeat": "count_expr:expr blocks:[Block]",
    },
)
_props = {
    f.name: f.shape
    for key in CHOICES["Block"][1].values()
    for f in RECORDS[key].fields
    if f.name not in ("id", "kind")
}
_props.update(size="size", encoding="codec")
_record("Props", " ".join(f"{k}?:{v}" for k, v in _props.items()))


# Hints are sparse. Only fields on the corresponding channel settings can
# affect a future profile, including when a transport has no settings yet.
def _hints() -> None:
    from dataclasses import fields

    from protobench_transports.network import TcpSettings, TlsSettings, UdpSettings
    from protobench_transports.ethernet_settings import EthernetSettings
    from protobench_transports.serial_settings import SerialSettings
    from protobench_transports.usb_settings import UsbSettings, HidSettings

    shapes: dict[type[object], str] = {
        str: "str",
        bool: "bool",
        tuple: "strings",
        TlsSettings: "TlsSettings",
    }
    for cls in (
        SerialSettings,
        TcpSettings,
        TlsSettings,
        UdpSettings,
        UsbSettings,
        HidSettings,
        EthernetSettings,
    ):
        defaults = cls()
        members: list[str] = []
        for f in fields(defaults):
            value: object = getattr(defaults, f.name)
            shape = shapes.get(type(value), "int")
            members.append(f"{f.name}?:{shape}")
        _record(cls.__name__, " ".join(members))
    _record("Pending", "")
    supported = {
        "tcp_client": "TcpSettings",
        "tcp_server": "TcpSettings",
        "udp": "UdpSettings",
        "serial": "SerialSettings",
        "usb": "UsbSettings",
        "hid": "HidSettings",
        "ethernet": "EthernetSettings",
    }
    _choice(
        "Hint",
        "kind",
        "id @",
        {k.value: "settings:" + supported.get(k.value, "Pending") for k in ChannelKind},
    )


_hints()


def _ref(name: str) -> Tree:
    if name.startswith("["):
        result: Tree = {"type": "array", "items": _ref(name[1:-1])}
        if name in ("[Variant]", "[Reply]"):
            result["minItems"] = 1
        return result
    if name.startswith("{"):
        return {
            "type": "object",
            "propertyNames": {"pattern": ID},
            "additionalProperties": _ref(name[1:-1]),
        }
    return {"$ref": f"#/$defs/{name}"}


_DEVICE_SCALARS = {
    "device_kind": {"const": DEVICE_KIND},
    "digest": _text(r"^[0-9a-f]{64}(?![\s\S])"),
    "fault": {"enum": ["silence", "garbage", "wrong_checksum", "flood"]},
    "copies": _int(2, 256),
}
SCALARS.update(_DEVICE_SCALARS)
_record(
    "Device",
    "format:device_kind format_version:version app:App protocol:id digest? "
    "initial_state?:id link?:DeviceLink rules:[DeviceRule]",
)
_record(
    "DeviceLink",
    "stall_until_ms?:delay late_ms?:delay chunk_size?:positive gap_ms?:delay up_ms?:ms down_ms?:ms",
)
_record(
    "DeviceRule",
    "id command:id params?:{scalar} address?:scalar state?:id after_ms?:delay "
    "next_state?:id values?:{scalar} values_expr?:{expr} delay_ms?:delay fault? "
    "garbage?:data count?:copies",
)


_EXP_KIND = EXPERIMENT_KIND
_exp_scalars_before = set(SCALARS)
_exp_records_before = set(RECORDS)

SCALARS.update(
    {
        "exp_kind": {"const": EXPERIMENT_KIND},
        "ident": _text(r"^[a-z][a-z0-9_]{0,31}$"),
        "param_value": {"type": ["string", "number", "boolean"]},
        "vtype": {"enum": ["int", "float", "bool", "string"]},
        "sample_time": {"enum": ["tx", "rx", "mid"]},
        "guard_action": {"enum": ["pause", "stop", "emergency_stop"]},
        "on_error_step": {"enum": ["inherit", "retry", "skip", "hold", "stop"]},
        "settle_mode": {"enum": ["within", "stable"]},
        "join_mode": {"enum": ["all", "any"]},
        "overrun_policy": {"enum": ["skip", "shift", "stop"]},
        "prompt_mode": {"enum": ["info", "confirm", "input"]},
        "on_timeout_step": {"enum": ["continue", "hold", "stop"]},
        "fault_action": {"enum": ["hold", "stop"]},
        "on_hold_timeout": {"enum": ["stop"]},
        "alignment_method": {"enum": ["rows", "linear", "hold", "nearest"]},
        "plot_time": {"enum": ["run", "absolute"]},
        "plot_axis": {"enum": ["left", "right"]},
    }
)
_record(
    "Experiment",
    "format:exp_kind format_version:version app:App id:ident name:str description?:str "
    "roles:[ExpRole] variables?:[ExpVariable] series?:[ExpSeries] monitors?:[ExpMonitor] "
    "guards?:[ExpGuard] program:[ExpStep] fault_policy?:ExpFaultPolicy "
    "alignment?:ExpAlignment plots?:[ExpPlot]",
)
_record(
    "ExpRole",
    "id:ident title?:str protocol:ExpProtocolRef profile?:str response_timeout_ms?:ms "
    "sample_time?:sample_time cleanup?:ExpCleanup",
)
_record("ExpProtocolRef", "id:id version?:str digest?:str file?:str")
_record("ExpCleanup", "deadline_ms:ms stage?:positive steps:[ExpStep]")
_record("ExpVariable", "id:ident type:vtype unit?:str initial?:param_value")
_record(
    "ExpSeries",
    "id:ident title?:str unit?:str source?:ExpSeriesSource expression?:expr base?:ident",
)
_record("ExpSampleBlock", "period_ms:positive samples:positive")
_record("ExpSeriesSource", "role:ident command:id field:id counted_csv?:ExpSampleBlock")
_record(
    "ExpSend",
    "role:ident command:id params?:{param_value} params_expr?:{expr} override?:Overrides "
    "await?:await timeout_ms?:ms retries?:retries",
)
_record(
    "ExpMonitor",
    "id:ident send:ExpSend period_ms:ms during_pause?:bool max_misses?:positive",
)
_record("ExpGuard", "id:ident when:expr action:guard_action message?:str")
_record("ExpBranch", "id:ident steps:[ExpStep]")
_choice(
    "ExpStep",
    "kind",
    "id:ident @ title?:str enabled?:bool on_error?:on_error_step",
    {
        "send": "send:ExpSend",
        "wait": "duration_ms?:ms until?:expr timeout_ms?:ms",
        "wait_frame": "send?:ExpSend role?:ident command?:id timeout_ms?:ms",
        "settle": "value:ident mode:settle_mode target?:expr tolerance:number hold_ms:ms "
        "timeout_ms:ms sample?:ExpSend period_ms?:ms min_samples?:positive max_gap_ms?:ms",
        "parallel": "branches:[ExpBranch] timeout_ms:ms join?:join_mode max_skew_ms?:ms",
        "loop": "count?:uint duration_ms?:ms until?:expr period_ms?:ms "
        "on_overrun?:overrun_policy index?:ident steps:[ExpStep]",
        "if": "when:expr then:[ExpStep] else?:[ExpStep]",
        "set": "variable:ident value:expr",
        "record": "series:strings",
        "prompt": "message:str mode:prompt_mode variable?:ident timeout_ms?:ms "
        "on_timeout?:on_timeout_step",
        "log": "message:str",
    },
)
_record(
    "ExpFaultPolicy",
    "on_step_error?:fault_action on_disconnect?:fault_action reconnect_wait_ms?:ms "
    "hold_timeout_ms?:ms on_hold_timeout?:on_hold_timeout",
)
_record("ExpAlignment", "method?:alignment_method max_gap_ms?:ms max_row_skew_ms?:ms")
_record(
    "ExpPlot",
    "id:ident title?:str x:ExpPlotX y:[ExpPlotY] alignment?:ExpAlignment "
    "template?:str style?:{scalar}",
)
_record("ExpPlotX", "time?:plot_time series?:ident")
_record("ExpPlotY", "id:ident series:ident axis?:plot_axis")

_EXPERIMENT_DEFS = frozenset(
    (set(SCALARS) - _exp_scalars_before) | (set(RECORDS) - _exp_records_before) | {"ExpStep"}
)


def _references(tree: Tree) -> set[str]:
    if "$ref" in tree:
        return {str(tree["$ref"]).split("/")[-1]}
    result: set[str] = set()
    for value in tree.values():
        if isinstance(value, dict):
            result.update(_references(cast(Tree, value)))
        elif isinstance(value, list):
            for item in cast(list[object], value):
                if isinstance(item, dict):
                    result.update(_references(cast(Tree, item)))
    return result


def schema(root: str = "Document") -> Tree:
    definitions: Tree = dict(SCALARS)
    extra = _ref("extra")
    definitions["extra"] = {
        "anyOf": [
            {"type": ["string", "boolean", "number"]},
            {"type": "array", "items": extra},
            {"type": "object", "propertyNames": {"pattern": KEY}, "additionalProperties": extra},
        ]
    }
    for name, record in RECORDS.items():
        definitions[name] = {
            "type": "object",
            "propertyNames": {"pattern": KEY},
            "required": [f.name for f in record.fields if f.required],
            "properties": {f.name: _ref(f.shape) for f in record.fields},
            "additionalProperties": extra,
        }
    for name, (_, cases) in CHOICES.items():
        definitions[name] = {"oneOf": [_ref(k) for k in cases.values()]}
    for name, options in UNIONS.items():
        definitions[name] = {"anyOf": [_ref(k) for k in options]}
    if root in ("Device", "Experiment"):
        used: set[str] = set()
        pending = {root}
        while pending:
            name = pending.pop()
            used.add(name)
            pending.update(_references(definitions[name]) - used)
        definitions = {k: v for k, v in definitions.items() if k in used}
    else:
        for key in (
            *_DEVICE_SCALARS,
            "Device",
            "DeviceLink",
            "DeviceRule",
            *_EXPERIMENT_DEFS,
        ):
            definitions.pop(key, None)
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        **_ref(root),
        "$defs": definitions,
    }
