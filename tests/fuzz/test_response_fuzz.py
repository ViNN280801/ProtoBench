"""Hypothesis fuzz for W23 response field parsing, matching, import and transaction state."""

import copy
from functools import partial
import json
from typing import Any

from hypothesis import example, given, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from protobench import lazy
from protobench.application.i18n.catalogue import load_catalogue
from protobench.domain.model.layout import Field, Repeat
from protobench.domain.model.protocol import Match, Receive, Settings
from protobench.domain.model.types import Invalid
from protobench.domain.receive import ResponseFramer, ResponsePlan
from protobench.domain.resolve.resolver import resolve
from protobench.infrastructure.formats import Codec, FormatError
from protobench.infrastructure.receive_regex import compile_pattern
from protobench.resource_files import read_resource

yaml = lazy.load("yaml")

CODEC = Codec(lazy.load)
COMP = partial(compile_pattern, load=lazy.load)
EN_KEYS = frozenset(load_catalogue(read_resource("locales", "en.toml")).messages)

TYPES = (
    "u8",
    "i8",
    "u16",
    "i16",
    "u24",
    "u32",
    "f32",
    "f64",
    "bcd",
    "ascii",
    "text",
    "bytes",
    "hex_text",
)
SCALES = [None, 0, 1, -1, 0.5, 0.001, -0.001, 2, 1e-200, 1e200, 100]
OFFSETS = [None, 0, 1, 2, 3, 8, -1, 65536, 1.5]
MARKERS = [None, "AA", "00 FF", "", "AA BB CC"]
TOKENS = [None, 0, 1, 2, 5, -1]
PARSERS = [None, "int", "float", "decimal"]


@st.composite
def field_dicts(draw: st.DrawFn) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": "field",
        "kind": "field",
        "type": draw(st.sampled_from(TYPES)),
        "representation": draw(st.sampled_from(["binary", "hex_upper"])),
    }
    if draw(st.booleans()):
        item["size"] = draw(st.integers(1, 8))
    elif draw(st.integers(0, 4)) == 0:
        item["size"] = "rest"
    order = draw(st.sampled_from([None, "big", "little"]))
    if order:
        item["byte_order"] = order
    for key, pool in (
        ("offset", OFFSETS),
        ("after_marker", MARKERS),
        ("token", TOKENS),
        ("text_parse", PARSERS),
        ("scale", SCALES),
    ):
        value = draw(st.sampled_from(pool))
        if value is not None:
            item[key] = value
    if draw(st.booleans()):
        bias = draw(st.sampled_from(SCALES))
        if bias is not None:
            item["offset_value"] = bias
    return item


def _cuts(data: bytes, points: list[int]) -> list[bytes]:
    cuts = sorted({p for p in points if 0 < p < len(data)})
    out: list[bytes] = []
    prev = 0
    for c in cuts:
        out.append(data[prev:c])
        prev = c
    out.append(data[prev:])
    return out


@given(
    st.lists(field_dicts(), min_size=1, max_size=4),
    st.binary(max_size=96),
    st.lists(st.integers(0, 96), max_size=10),
)
@example([{"type": "u16", "scale": 0.001, "offset": 0}], b"\x01\x00", [])
@example([{"type": "text", "token": 0, "text_parse": "float"}], b"NaN", [])
def test_response_layout_and_parse_total(
    fields: list[dict[str, Any]], data: bytes, points: list[int]
) -> None:
    unique: list[dict[str, Any]] = []
    for i, f in enumerate(fields):
        g = dict(f)
        g["id"] = f"f{i}"
        unique.append(g)
    blocks = [{"id": "c", "kind": "code"}, *unique]
    tree: dict[str, Any] = {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "1.0.0.0"},
        "protocol": {"id": "p", "name": "P"},
        "defaults": {
            "layout": {"blocks": [{"id": "c", "kind": "code"}]},
            "receive": {"mode": "fixed", "size": 4},
        },
        "commands": [
            {
                "id": "A",
                "name": "A",
                "code": "51",
                "params": [{"id": "p", "type": "u8", "default": 1}],
                "response": {"match": {"mode": "next"}, "layout": {"blocks": blocks}},
            }
        ],
    }
    try:
        doc = CODEC.validate(tree)
        proto = doc.protocol
        plan = ResponsePlan.for_command(resolve(proto, "A"), compiler=COMP, message=True)
        framer = plan.create_framer()
    except FormatError as exc:
        assert exc.problem.code in EN_KEYS and exc.problem.path
        return
    except Invalid as exc:
        assert exc.problem.code in EN_KEYS
        return

    assert isinstance(plan.matches(data), bool)
    out = []
    for piece in _cuts(data, points):
        out.extend(framer.feed(piece, 0, complete=True))
    out.extend(framer.finish(0))
    assert framer.errors == sum(f.problem is not None for f in out)
    for frame in out:
        if frame.problem is not None:
            assert not frame.matches and frame.problem.code in EN_KEYS
        for item in frame.values:
            assert 0 <= item.start <= item.end <= len(frame.logical)
            assert len(item.raw) == item.end - item.start


@given(
    st.integers(0, 255),
    st.integers(-(2**31), 2**31 - 1),
    st.lists(st.integers(0, 9), max_size=20),
)
@example(2, 12345, [1, 4])
def test_repeat_scale_chunk_invariance(count_byte: int, absorb: int, cuts: list[int]) -> None:
    blocks = (
        Field("n", "u8"),
        Repeat("items", count_expr="min(n, 4)", blocks=(Field("x", "u8"),)),
        Field("absorb", "i32", byte_order="little", scale=0.001, unit="mAU"),
        Field("pad", "bytes", size="rest"),
    )
    plan = ResponsePlan(
        settings=Settings(receive=Receive("fixed", size=9)),
        blocks=blocks,
        match=Match("next"),
        compiler=COMP,
    )
    wire = (
        bytes([count_byte])
        + b"\x07" * min(count_byte, 4)
        + absorb.to_bytes(4, "little", signed=True)
    ).ljust(9, b"\x00")

    def run(chunks: list[bytes]) -> list[Any]:
        fr: ResponseFramer = plan.create_framer()
        frames = []
        for chunk in chunks:
            frames.extend(fr.feed(chunk, 0))
        frames.extend(fr.finish(0))
        return frames

    full = run([wire])
    assert full == run(_cuts(wire, cuts))
    (frame,) = full
    if count_byte <= 4:
        assert frame.problem is None and frame.matches
        vals = {v.path: v.value for v in frame.values}
        assert abs(float(vals["absorb"]) - absorb * 0.001) < 1e-6


@st.composite
def hostile_value(draw: st.DrawFn) -> Any:
    return draw(
        st.one_of(
            st.none(),
            st.booleans(),
            st.integers(min_value=-(2**63), max_value=2**64),
            st.sampled_from([float("nan"), float("inf"), float("-inf"), 1e308]),
            st.text(max_size=200),
            st.lists(st.integers(0, 255), max_size=5),
            st.dictionaries(st.text("ab", max_size=3), st.integers(0, 5), max_size=3),
        )
    )


@st.composite
def mutated_protocol(draw: st.DrawFn) -> dict[str, Any]:
    tree: dict[str, Any] = {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "1.0.0.0"},
        "protocol": {"id": "p", "name": "P"},
        "defaults": {
            "layout": {"blocks": [{"id": "c", "kind": "code"}]},
            "receive": {"mode": "terminator", "terminator": "0D"},
        },
        "commands": [
            {
                "id": "A",
                "name": "A",
                "code": "51",
                "params": [{"id": "p", "type": "u8", "default": 2}],
                "response": {
                    "match": {"mode": "echo"},
                    "layout": {
                        "blocks": [
                            {"id": "c", "kind": "code"},
                            {"id": "v", "kind": "field", "type": "u16"},
                        ]
                    },
                },
            }
        ],
    }
    resp = tree["commands"][0]["response"]
    leaves = [
        (resp["match"], "mode"),
        (resp["match"], "offset"),
        (resp["match"], "pattern"),
        (resp["match"], "timeout_ms"),
        (resp, "separator"),
        (resp, "error_codes"),
        (resp["layout"]["blocks"][1], "scale"),
        (resp["layout"]["blocks"][1], "offset"),
        (resp["layout"]["blocks"][1], "token"),
        (resp["layout"]["blocks"][1], "after_marker"),
        (resp["layout"]["blocks"][1], "size"),
        (tree["commands"][0], "direction"),
        (tree["commands"][0], "await"),
    ]
    for parent, key in draw(st.lists(st.sampled_from(leaves), min_size=1, max_size=6)):
        if draw(st.booleans()):
            parent[key] = draw(hostile_value())
        else:
            parent.pop(key, None)
    return tree


@given(mutated_protocol(), st.sampled_from(["json", "yaml"]))
def test_response_config_import_total(tree: dict[str, Any], fmt: str) -> None:
    payload = (
        json.dumps(tree, allow_nan=True).encode()
        if fmt == "json"
        else yaml.safe_dump(tree, allow_unicode=False).encode()
    )
    try:
        doc = CODEC.decode(payload, fmt)
    except FormatError as exc:
        assert exc.problem.code in EN_KEYS and exc.problem.path
        return
    assert doc.protocol is not None
    try:
        plan = ResponsePlan.for_command(resolve(doc.protocol, "A"), params={"p": 2}, compiler=COMP)
        assert isinstance(plan.matches(b"\x51\x00\x02\r"), bool)
    except Invalid as exc:
        assert exc.problem.code in EN_KEYS


@given(
    st.sampled_from(["json", "yaml", "ini"]),
    st.binary(min_size=1, max_size=24),
    st.lists(st.integers(0, 100), max_size=12),
)
@example("json", b"\x00", [0])
@example("json", b"\x00", [0, 0])
def test_mutated_serialized_response_bytes_total(
    fmt: str, noise: bytes, positions: list[int]
) -> None:
    doc = CODEC.validate(rich_base_tree())
    original = CODEC.encode(doc, fmt)
    base = bytearray(original)
    seen: set[int] = set()
    for p in positions:
        if base:
            idx = p % min(len(base), 4096)
            if idx in seen:
                continue
            seen.add(idx)
            mask = noise[idx % len(noise)] or 0xA5
            base[idx] ^= mask
    payload = bytes(base[:4096])
    if positions and base:
        assert payload != original[:4096]
    try:
        decoded = CODEC.decode(payload, fmt)
    except FormatError as exc:
        assert exc.problem.code in EN_KEYS
        return
    assert decoded.protocol is not None


def rich_base_tree() -> dict[str, Any]:
    from lumex_samples import rid_protocol_tree

    return copy.deepcopy(rid_protocol_tree())


class TxStateMachine(RuleBasedStateMachine):
    """ES A-8 state machine checked against an independent byte-level match oracle."""

    def __init__(self) -> None:
        super().__init__()
        self.pending: int | None = None
        self.framer: ResponseFramer | None = None
        self.completed: list[bytes] = []
        self.inbound = self._make_unsolicited()
        self.ambient = ResponsePlan.for_ambient(self.inbound.settings, (self.inbound,))
        self.idle_framer = self.ambient.create_framer(datagram=True)

    @staticmethod
    def _make_unsolicited() -> ResponsePlan:
        from protobench.domain.model.protocol import Command, Protocol

        cmd = Command(
            "u",
            None,
            response=(Field("tag", "u8", value=0x99), Field("v", "u8")),
            direction="unsolicited",
            match=Match(mode="fixed", offset=0, expected=b"\x99"),
        )
        proto = Protocol((), (cmd,), Settings(receive=Receive("fixed", size=2)))
        return ResponsePlan.for_command(resolve(proto, "u"), compiler=COMP, message=True)

    @staticmethod
    def _make_request(p: int, inbound: ResponsePlan) -> tuple[ResponsePlan, ResponseFramer]:
        from protobench.domain.model.protocol import Command, Parameter, Protocol

        blocks = (Field("code_echo", "u8"), Field("echo_p", "u8"), Field("v", "u8"))
        cmd = Command(
            "r",
            b"\x51",
            params=(Parameter("p", "u8"),),
            response=blocks,
            match=Match("param", offset=1, param="p"),
        )
        proto = Protocol((), (cmd,), Settings(receive=Receive("fixed", size=3)))
        plan = ResponsePlan.for_command(
            resolve(proto, "r"),
            params={"p": p},
            compiler=COMP,
            message=True,
            inbound=(inbound,),
        )
        return plan, plan.create_framer(datagram=True)

    @rule(p=st.integers(0, 255))
    def start_request(self, p: int) -> None:
        self.pending = p
        self.framer = self._make_request(p, self.inbound)[1]

    @rule(data=st.binary(min_size=1, max_size=9))
    def feed_bytes(self, data: bytes) -> None:
        if self.pending is None or self.framer is None:
            return
        pending = self.pending
        for frame in self.framer.feed(data, 0):
            oracle = (
                frame.problem is None
                and len(frame.logical) == 3
                and frame.logical[1:2] == bytes([pending])
            )
            assert frame.matches is oracle
            if oracle:
                self.completed.append(frame.wire)
                self.pending = None
                break  # remaining frames in the read belong to later/idle traffic

    @rule()
    def timeout(self) -> None:
        self.pending = None

    @rule(data=st.binary(min_size=1, max_size=6))
    def idle_traffic(self, data: bytes) -> None:
        if self.pending is None:
            for frame in self.idle_framer.feed(data, 0):
                assert not frame.matches
                if frame.command_id == "u":
                    assert any(v.id == "v" for v in frame.values)

    @invariant()
    def pending_in_range(self) -> None:
        assert self.pending is None or 0 <= self.pending <= 255


TestTxStateMachine = TxStateMachine.TestCase


@given(marker_data=st.lists(st.integers(0, 255), min_size=0, max_size=40))
@example(marker_data=[58, 1, 58, 2, 58, 3])
@example(marker_data=[58, 0, 58, 0])
def test_after_marker_search_origin_never_duplicates_earlier_hit(marker_data: list[int]) -> None:
    from protobench.domain.model.layout import Repeat

    data = bytes(marker_data)
    plan = ResponsePlan(
        settings=Settings(receive=Receive("none")),
        blocks=(Repeat("r", "3", (Field("v", "u8", after_marker=b":"),)),),
        match=Match("next"),
    )
    try:
        result = plan.decode(data)
    except Invalid as exc:
        assert exc.problem.code in EN_KEYS
        return
    vals = [v.value for v in result.values if v.field]
    assert len(vals) == 3
    starts = [v.start for v in result.values if v.field]
    assert starts[0] < starts[1] < starts[2]
    for item in result.values:
        if item.field:
            assert data[item.start - 1] == 58
    assert isinstance(data, bytes) and marker_data is not None


@given(seq=st.lists(st.integers(0, 2), min_size=1, max_size=20))
@example(seq=[0])
@example(seq=[1, 1, 0])
def test_next_request_state_machine_never_completes_on_ambiguous_inbound(seq: list[int]) -> None:
    from protobench.domain.model.protocol import Command, Protocol

    def rule_plan(cid: str, tag: int) -> ResponsePlan:
        cmd = Command(
            cid,
            None,
            response=(Field("tag", "u8", value=tag), Field("v", "u8")),
            direction="unsolicited",
            match=Match("fixed", offset=0, expected=bytes([tag])),
        )
        return ResponsePlan.for_command(
            resolve(Protocol((), (cmd,), Settings(receive=Receive("fixed", size=2))), cid),
            message=True,
        )

    u1, u2 = rule_plan("u1", 0x99), rule_plan("u2", 0x99)
    nxt = ResponsePlan(
        settings=Settings(receive=Receive("fixed", size=2)),
        command_code=None,
        blocks=(Field("a", "u8"), Field("b", "u8")),
        match=Match("next"),
        inbound=(u1, u2),
    )
    fr = nxt.create_framer(datagram=True)
    pending = True
    tags = (0x99, 0x51, 0x52)
    for step in seq:
        frame_bytes = bytes([tags[step], step])
        for frame in fr.feed(frame_bytes, 0, complete=True):
            hits = sum(1 for r in (u1, u2) if r.matches(frame.logical))
            if hits >= 2:
                assert not frame.matches
                assert pending, "ambiguous frame must leave pending next request unresolved"
                assert frame.problem is not None and frame.problem.code in EN_KEYS
            elif hits == 1:
                assert not frame.matches and frame.unsolicited
                assert pending
            else:
                assert frame.matches is True and frame.problem is None
                assert frame.matches is (hits == 0)


@example(count=4, n_variants=64, raw=b"\x01" * 260)
@example(count=8, n_variants=48, raw=b"\x00" * 520)
@given(
    count=st.integers(0, 16),
    n_variants=st.integers(1, 64),
    raw=st.binary(min_size=0, max_size=600),
)
def test_variant_global_budget_ceiling_never_amplifies_work(
    count: int, n_variants: int, raw: bytes
) -> None:
    inner = (Field("a", "u8"), Field("b", "u8"))
    layout = (
        Field("tag", "u8", value=7),
        Repeat("r", str(count), inner),
        Field("tail", "bytes", size="rest"),
    )
    pool = ("False", "True", "tag == 7", "tag == 9")
    whens = tuple(pool[i % len(pool)] for i in range(n_variants))
    plan = ResponsePlan(
        settings=Settings(receive=Receive("none")),
        alternatives=tuple([layout] * n_variants),
        variant_when=whens,
        match=Match("next"),
    )
    try:
        res = plan.decode(raw)
    except Invalid as exc:
        assert exc.problem.code in EN_KEYS
    else:
        assert len(res.values) <= 16384
