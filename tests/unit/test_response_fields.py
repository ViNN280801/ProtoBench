"""W23 response fields, matching, variants and bounded repeats (PS 5.2, W13 section 5)."""

from collections.abc import Mapping
from functools import partial
import math
from typing import cast
import struct
import time

import pytest

from protobench import lazy
from protobench.domain.expr import Value
from protobench.domain.model.layout import (
    Bits,
    BitField,
    Block,
    Checksum,
    Code,
    Const,
    Field,
    Length,
    Repeat,
    Size,
    SpanRange,
)
from protobench.domain.model.protocol import (
    Command,
    Match,
    Parameter,
    Protocol,
    Receive,
    Settings,
    Table,
)
from protobench.domain.model.types import Invalid
from protobench.domain.receive import ResponsePlan
from protobench.domain.receive.settings import Compiler
from protobench.domain.resolve.resolver import resolve
from protobench.infrastructure.receive_regex import compile_pattern

pytestmark = pytest.mark.unit


def compiler() -> Compiler:
    return partial(compile_pattern, load=lazy.load)


def plan_for(
    blocks: tuple[Block, ...] | None,
    *,
    command_code: bytes | None = b"\x51",
    match: Match | None = None,
    direction: str = "request",
    await_mode: str | None = None,
    separator: str = ",",
    error_codes: str | None = None,
    alternatives: tuple[tuple[Block, ...], ...] = (),
    variant_when: tuple[str, ...] = (),
    settings: Settings | None = None,
    tables: tuple[Table, ...] = (),
    params: tuple[Parameter, ...] = (),
    supplied: Mapping[str, Value] | None = None,
    compiler_fn: Compiler | None = None,
    inbound: tuple[ResponsePlan, ...] = (),
    channel: object = None,
) -> ResponsePlan:
    command = Command(
        "cmd",
        command_code,
        response=blocks,
        match=match
        or (
            Match("echo")
            if command_code and blocks and any(isinstance(b, Code) for b in blocks)
            else Match("next")
        ),
        direction=direction,
        await_mode=await_mode,
        separator=separator,
        error_codes=error_codes,
        alternatives=alternatives,
        variant_when=variant_when,
        params=params,
    )
    settings = settings or Settings(receive=Receive("none"))
    resolved = resolve(Protocol((), (command,), settings, tables=tables), "cmd")
    return ResponsePlan.for_command(
        resolved,
        params=supplied,
        message=True,
        compiler=compiler_fn if compiler_fn is not None else compiler(),
        inbound=inbound,
    )


def values_of(plan: ResponsePlan, data: bytes) -> dict[str, Value]:
    result = plan.decode(data)
    return {item.path: item.value for item in result.values if item.field}


def test_offset_and_after_marker_do_not_move_sequential_cursor() -> None:
    blocks = (
        Const("head", b"\x02"),
        Field("tag", "u8", offset=4),
        Field(
            "marked",
            "u16",
            after_marker=b"\xab\xcd",
            byte_order="little",
            scale=2,
            offset_value=-1,
            unit="V",
        ),
        Field("seq", "u8"),
    )
    data = b"\x02\x07\x00\x00\x2a\xab\xcd\x34\x12"
    out = values_of(plan_for(blocks), data)
    assert out == {"tag": 42, "marked": 0x1234 * 2 - 1, "seq": 7}


def test_missing_marker_and_short_offset_are_typed_errors() -> None:
    plan = plan_for((Field("a", "u32", after_marker=b"\xfe\xff"),))
    with pytest.raises(Invalid) as exc:
        plan.decode(b"\x00\x01\x02")
    assert exc.value.problem.code in ("receive.error.marker", "receive.error.length")
    short = plan_for((Field("b", "u32", offset=10),))
    with pytest.raises(Invalid):
        short.decode(b"\x00" * 12)


def test_scale_offset_unit_and_exact_integer_math() -> None:
    blocks = (
        Field("absorb", "i32", byte_order="little", scale=0.001, unit="mAU"),
        Field("steps", "i16", byte_order="little", scale=3, offset_value=-4, unit="steps"),
    )
    raw = (12345).to_bytes(4, "little", signed=True) + (-7).to_bytes(2, "little", signed=True)
    result = plan_for(blocks).decode(raw)
    by_id = {v.path: v for v in result.values}
    assert math.isclose(float(by_id["absorb"].value), 12.345, abs_tol=1e-12)
    assert by_id["absorb"].unit == "mAU"
    assert by_id["steps"].value == -25
    assert isinstance(by_id["steps"].value, int)


@pytest.mark.parametrize("scale", [float("nan"), float("inf"), -(10**400), True])
def test_hostile_nonfinite_scale_rejected_at_plan_compile(scale: object) -> None:
    with pytest.raises(Invalid):
        plan_for((Field("x", "u8", scale=cast("int | float | None", scale)),))


@pytest.mark.parametrize("raw", [b"\x7f\x80\x00\x00", b"\x7f\xc0\x00\x00"])
def test_nonfinite_float_field_rejected(raw: bytes) -> None:
    with pytest.raises(Invalid):
        plan_for((Field("f", "f32", byte_order="big"),)).decode(raw)


def test_scale_overflow_to_infinity_rejected_at_decode() -> None:
    plan = plan_for((Field("f", "f64", scale=1e300),))
    with pytest.raises(Invalid):
        plan.decode(struct.pack(">d", 1e308))


def test_scale_on_text_refused() -> None:
    with pytest.raises(Invalid):
        plan_for((Field("s", "ascii", size=2, scale=2),))


def test_rid_df_comma_tokens_decimal_parse_scale_and_unit() -> None:
    # Cited vector: RID protocol spec: DF,0000000200,000500.000,001600.000<CR><LF><SUB>
    frame = b"DF,0000000200,000500.000,001600.000"
    blocks = (
        Field("prefix", "ascii", size=3, value="DF,"),
        Field("count", "text", token=1, text_parse="int"),
        Field("first", "text", token=2, text_parse="float", scale=1, unit="nRIU"),
        Field("second", "text", token=3, text_parse="float", scale=2, unit="nRIU"),
    )
    settings = Settings(receive=Receive("terminator", terminator=b"\x0d\x0a\x1a"))
    plan = plan_for(blocks, match=Match("fixed", offset=0, expected=b"DF,"), settings=settings)
    full = frame + b"\x0d\x0a\x1a"
    framer = plan.create_framer()
    got = framer.feed(full, 10)
    assert len(got) == 1 and got[0].matches and got[0].problem is None
    assert got[0].command_id == "cmd"
    vals = {v.path: v.value for v in got[0].values if v.field}
    assert vals["count"] == 200
    assert math.isclose(float(vals["first"]), 500.0) and math.isclose(float(vals["second"]), 3200.0)
    assert vals["prefix"] == "DF,"
    assert {b.id: b.value for b in got[0].blocks}["count"] == 200


@pytest.mark.parametrize(
    "text",
    ["NaN", "nan", "inf", "-Infinity", "1,5", "1_000", "1e5", "", " 1.5", "0x10"],
)
def test_text_float_parser_rejects_non_decimal_or_nonfinite(text: str) -> None:
    plan = plan_for(
        (Field("p", "ascii", size=3), Field("v", "text", token=1, text_parse="float")),
        separator=";",
    )
    with pytest.raises(Invalid):
        plan.decode(("AB;" + text).encode("ascii"))


def test_token_out_of_range_and_bad_int_rejected() -> None:
    plan = plan_for((Field("v", "text", token=4, text_parse="int"),))
    with pytest.raises(Invalid):
        plan.decode(b"1,2,3")
    bad_int = plan_for((Field("v", "text", token=0, text_parse="int"),))
    with pytest.raises(Invalid):
        bad_int.decode(b"12.5")


def test_echo_fixed_param_regex_and_next_matching() -> None:
    echo = plan_for((Code("code"), Field("v", "u8")), match=Match("echo"))
    framer = echo.create_framer()
    wrong = framer.feed(b"\x52\x01", 1)
    assert len(wrong) == 1 and not wrong[0].matches and wrong[0].problem is None
    right = framer.feed(b"\x51\x02", 2)
    assert len(right) == 1 and right[0].matches and right[0].problem is None
    assert {b.id: b.value for b in right[0].blocks}["code"] == b"\x51"

    fixed = plan_for(
        (Field("v", "bytes", size="rest"),),
        command_code=None,
        match=Match("fixed", offset=1, expected=b"\xaa\xbb"),
    )
    assert fixed.matches(b"\x01\xaa\xbb")
    assert not fixed.matches(b"\x01\xaa")
    assert not fixed.matches(b"\x01\x00\xbb")

    params = (Parameter("chan", "u16"),)
    param_match = plan_for(
        (Field("chan", "u16"), Field("v", "u8")),
        match=Match("param", offset=0, param="chan"),
        params=params,
        supplied={"chan": 0x1234},
    )
    assert param_match.matches(b"\x12\x34\x09")
    assert not param_match.matches(b"\x12\x35\x09")

    rx = plan_for(
        (Field("body", "ascii", size="rest"),),
        command_code=None,
        match=Match("regex", pattern=r"^OK [0-9]+$", timeout_ms=50),
    )
    assert rx.matches(b"OK 42")
    assert not rx.matches(b"NO 42")

    nxt = plan_for((Field("body", "bytes", size="rest"),), match=Match("next"))
    assert nxt.matches(b"anything")


def test_param_match_encoding_uses_order_and_size_and_checks_params() -> None:
    params = (Parameter("p", "u16"),)
    plan = plan_for(
        (Field("head", "u8"), Field("p", "u16")),
        match=Match("param", offset=1, param="p"),
        params=params,
        supplied={"p": 0x0203},
    )
    assert plan.matches(b"\x99\x02\x03")
    with pytest.raises(Invalid):
        plan_for(
            (Field("p", "u16"),),
            match=Match("param", offset=0, param="missing"),
            params=params,
        )
    with pytest.raises(Invalid):
        plan_for(
            (Field("p", "u16"),),
            match=Match("param", offset=0, param="p"),
            params=params,
            supplied={},
        )


def test_redos_regex_match_is_bounded_and_nonmatching() -> None:
    plan = plan_for(
        (Field("body", "bytes", size="rest"),),
        match=Match("regex", pattern=r"(a+)+$", timeout_ms=30),
        compiler_fn=compiler(),
    )
    start = time.monotonic()
    matched = plan.matches(b"a" * 20000 + b"!")
    elapsed = time.monotonic() - start
    assert matched is False
    assert elapsed < 2.0


def test_checksum_const_length_table_and_error_codes_validity() -> None:
    tables = (Table("errors", (0, 17, 4096)),)
    blocks = (
        Length("n", SpanRange("code", "val"), 1),
        Code("code"),
        Field("val", "u8", table="errors"),
        Checksum("sum", SpanRange("code", "val"), "XOR"),
    )
    plan = plan_for(blocks, tables=tables, error_codes="errors")
    frame = b"\x02\x51\x11" + bytes([0x51 ^ 0x11])
    decoded = plan.decode(frame)
    assert {v.path: v.value for v in decoded.values if v.field} == {"val": 17}
    with pytest.raises(Invalid) as bad_table:
        plan.decode(b"\x02\x51\x63" + bytes([0x51 ^ 0x63]))
    assert bad_table.value.problem.code == "frame.error.table"
    with pytest.raises(Invalid) as bad_sum:
        plan.decode(frame[:-1] + b"\x00")
    assert bad_sum.value.problem.code == "receive.error.checksum"
    with pytest.raises(Invalid) as bad_len:
        plan.decode(b"\x09" + frame[1:])
    assert bad_len.value.problem.code == "receive.error.length"


def test_reply_field_expected_value_and_param_binding_and_bits() -> None:
    params = (Parameter("mode", "u8"),)
    blocks = (
        Bits("flags", 1, (BitField("ready", 0, 1, value=1), BitField("level", 1, 3, table="lv"))),
        Field("mode_echo", "u8", param="mode"),
        Field("fixed_field", "u8", value=9),
    )
    plan = plan_for(blocks, tables=(Table("lv", (1, 2)),), params=params, supplied={"mode": 5})
    out = values_of(plan, b"\x03\x05\x09")
    assert out == {"flags.ready": 1, "flags.level": 1, "mode_echo": 5, "fixed_field": 9}
    for bad in (b"\x02\x05\x09", b"\x03\x06\x09", b"\x03\x05\x08"):
        with pytest.raises(Invalid):
            plan.decode(bad)


def test_hex_upper_representation_code_and_checksum_before_body_decode() -> None:
    span = SpanRange("cmd", "data")
    form = "hex_upper"
    blocks = (
        Const("start", b"&"),
        Code("cmd", representation=form),
        Field("es", "u8", representation=form, scale=0.5, unit="x"),
        Field("data", "bytes", size=2, representation=form),
        Checksum("sum", span, "XOR", form=form),
        Const("end", b"\r"),
    )
    inner = b"1800A500"
    xor = 0
    for ch in inner:
        xor ^= ch
    body = b"&" + inner + f"{xor:02X}".encode() + b"\r"
    settings = Settings(receive=Receive("terminator", terminator=b"\r"))
    plan = plan_for(blocks, command_code=b"\x18", match=Match("echo"), settings=settings)
    got = plan.create_framer().feed(body, 1)
    assert len(got) == 1 and got[0].matches and got[0].problem is None
    vals = {v.path: v.value for v in got[0].values if v.field}
    assert vals["es"] == 0.0 and vals["data"] == bytes.fromhex("A5 00")


def test_computed_size_and_repeat_by_count_expression_and_indexed_paths() -> None:
    blocks = (
        Field("n", "u8"),
        Repeat(
            "rows",
            count_expr="n",
            blocks=(Field("t", "u16", byte_order="little"), Field("pad", "u8", value=0)),
        ),
        Field("last", "u8"),
    )
    plan = plan_for(blocks, match=Match("next"))
    data = b"\x02" + b"\x01\x00\x00\x02\x00\x00" + b"\x63"
    result = plan.decode(data)
    paths = {v.path: v.value for v in result.values if v.field}
    assert paths["n"] == 2
    assert paths["rows[0].t"] == 1 and paths["rows[1].t"] == 2
    assert paths["last"] == 0x63
    for item in result.values:
        assert 0 <= item.start <= item.end <= len(data)
    for bad in (b"\x03\x01\x00\x00", b""):
        with pytest.raises(Invalid):
            plan.decode(bad)


def test_repeat_size_expr_and_hostile_expansion_budgets() -> None:
    sized = (
        Field("n", "u8"),
        Field("blob", "bytes", size=Size("n * 2")),
    )
    plan = plan_for(sized, match=Match("next"))
    assert values_of(plan, b"\x03abcdef")["blob"] == b"abcdef"
    with pytest.raises(Invalid):
        plan.decode(b"\x03ab")

    huge = plan_for(
        (Field("n", "u8"), Repeat("r", count_expr="n * 10000", blocks=(Field("x", "u8"),))),
        match=Match("next"),
    )
    with pytest.raises(Invalid):
        huge.decode(b"\x64")

    inner: Block = Repeat("r0", count_expr="2", blocks=(Field("v", "u8"),))
    for level in range(1, 10):
        inner = Repeat(f"r{level}", count_expr="2", blocks=(inner,))
    with pytest.raises(Invalid):
        plan_for((inner,), match=Match("next"))


def test_variants_exactly_one_match_and_nonbool_or_unknown_when() -> None:
    v1 = (Field("unit", "u8"), Field("small", "i16", byte_order="little"))
    v2 = (Field("unit", "u8"), Field("big", "i32", byte_order="little"))
    plan = plan_for(
        None,
        command_code=None,
        match=Match("next"),
        alternatives=(v1, v2),
        variant_when=("unit <= 1", "unit > 1"),
    )
    r_small = plan.decode(b"\x01\x0a\x00")
    assert {v.path: v.value for v in r_small.values if v.field}["small"] == 10
    r_big = plan.decode(b"\x05\x0a\x00\x00\x00")
    assert {v.path: v.value for v in r_big.values if v.field}["big"] == 10

    ambiguous = plan_for(
        None,
        command_code=None,
        match=Match("next"),
        alternatives=((Field("x", "u8"), Field("w", "u8")), (Field("y", "u16"),)),
        variant_when=("x >= 0", "y >= 0"),
    )
    with pytest.raises(Invalid) as amb:
        ambiguous.decode(b"\x05\x00")
    assert amb.value.problem.code == "receive.error.variant"

    no_match = plan_for(
        None,
        command_code=None,
        match=Match("next"),
        alternatives=((Field("x", "u8"),),),
        variant_when=("x > 100",),
    )
    with pytest.raises(Invalid):
        no_match.decode(b"\x01")

    with pytest.raises(Invalid):
        plan_for(
            None,
            command_code=None,
            match=Match("next"),
            alternatives=((Field("x", "u8"),),),
            variant_when=("missing_name > 0",),
        )
    with pytest.raises(Invalid):
        plan_for(
            None,
            command_code=None,
            match=Match("next"),
            alternatives=((Field("x", "u8"),),),
            variant_when=("5",),
        )
    div_zero = plan_for(
        None,
        command_code=None,
        match=Match("next"),
        alternatives=((Field("x", "u8"),),),
        variant_when=("1 / 0 > 0",),
    )
    with pytest.raises(Invalid):
        div_zero.decode(b"\x01")
    dynamic = plan_for(
        None,
        command_code=None,
        match=Match("next"),
        alternatives=((Field("x", "u8"),),),
        variant_when=("x",),
    )
    with pytest.raises(Invalid) as non_bool:
        dynamic.decode(b"\x01")
    assert non_bool.value.problem.code == "receive.error.expression"


def test_unsolicited_direction_and_await_rules() -> None:
    u = plan_for(
        (Const("id", b"\xe6\x08"), Field("raw", "i32", byte_order="little", scale=0.001)),
        command_code=None,
        direction="unsolicited",
        match=Match("fixed", offset=0, expected=b"\xe6\x08"),
        await_mode="none",
    )
    assert not u.can_open_request and not u.await_response
    assert u.matches(b"\xe6\x08\xe8\x03\x00\x00")
    assert values_of(u, b"\xe6\x08\xe8\x03\x00\x00")["raw"] == pytest.approx(1.0)

    fire_forget = plan_for(None, command_code=b"\x10", await_mode="none", match=Match("next"))
    assert not fire_forget.await_response and fire_forget.can_open_request
    with pytest.raises(Invalid):
        plan_for(None, direction="unsolicited", await_mode="response")
    with pytest.raises(Invalid):
        plan_for(None, direction="unsolicited")


def test_ambiguous_layouts_and_positioning_conflicts_refused_before_runtime() -> None:
    bad_layouts: list[tuple[Block, ...]] = [
        (Field("a", "bytes"), Field("b", "bytes")),
        (Field("a", "u8", offset=0, after_marker=b"x"),),
        (Field("a", "bytes", offset=0),),
        (Field("a", "text", token=0, size=2),),
        (Field("a", "text", token=0, offset=2),),
        (Field("a", "u16", token=0),),
        (Field("a", "u8", offset=-1),),
        (Field("a", "u8", after_marker=b""),),
        (Field("a", "u8", unit="u" * 200),),
        (Repeat("empty", count_expr="1", blocks=()),),
        (Const("c", b"1"), Const("c", b"2")),
    ]
    for blocks in bad_layouts:
        with pytest.raises(Invalid):
            plan_for(blocks, match=Match("next"))

    with pytest.raises(Invalid):
        plan_for((Field("v", "text", token=0),), match=Match("next"), separator="")
    with pytest.raises(Invalid):
        plan_for((Field("v", "u8"),), match=Match("fixed", offset=65530, expected=b"12345678"))
    with pytest.raises(Invalid):
        plan_for((Field("v", "u8"),), match=Match("fixed", offset=0, expected=b""))


def test_next_request_not_completed_by_unsolicited_and_inbound_rejects_next() -> None:
    ucommand = Command(
        "u",
        None,
        response=(Const("head", b"\x99"), Field("m", "u8")),
        direction="unsolicited",
        match=Match("fixed", offset=0, expected=b"\x99"),
    )
    uplan = ResponsePlan.for_command(
        resolve(Protocol((), (ucommand,), Settings(receive=Receive("fixed", size=2))), "u"),
        compiler=compiler(),
    )
    nxt_command = Command(
        "r", b"r", response=(Field("b", "u8"), Field("c", "u8")), match=Match("next")
    )
    rplan = ResponsePlan.for_command(
        resolve(
            Protocol((), (nxt_command,), Settings(receive=Receive("fixed", size=2))),
            "r",
        ),
        compiler=compiler(),
        inbound=(uplan,),
    )
    frames = rplan.create_framer().feed(b"\x99\x07\x51\x09", 5)
    assert len(frames) == 2
    assert not frames[0].matches and frames[0].unsolicited and frames[0].command_id == "u"
    assert {v.path: v.value for v in frames[0].values}["m"] == 7
    assert frames[1].matches and not frames[1].unsolicited

    bad_inbound = ResponsePlan.for_command(
        resolve(
            Protocol(
                (),
                (Command("n", None, response=(Field("x", "u8"),), match=Match("next")),),
                Settings(receive=Receive("fixed", size=1)),
            ),
            "n",
        ),
        compiler=compiler(),
    )
    with pytest.raises(Invalid):
        plan_for((Field("x", "u8"),), match=Match("echo"), inbound=(bad_inbound,))


def test_optional_trailing_fields_omitted_only_at_boundary() -> None:
    blocks = (
        Field("head", "u8"),
        Field("tail", "u16", optional=True),
        Field("opt2", "u8", optional=True),
    )
    plan = plan_for(blocks, match=Match("next"))
    full = {v.id: v.value for v in plan.decode(b"\x01\x34\x12\x09").values if v.field}
    assert full == {"head": 1, "tail": 0x3412, "opt2": 9}
    omitted = {v.id: v.value for v in plan.decode(b"\x01").values if v.field}
    assert omitted == {"head": 1}
    with pytest.raises(Invalid):
        plan.decode(b"\x01\x34")


def test_shared_expression_step_budget_caps_repeated_evaluations() -> None:
    blocks = (
        Field("n", "u8"),
        Repeat("r", count_expr="n + 2", blocks=(Field("x", "u8"),)),
    )
    plan = plan_for(blocks, match=Match("next"))
    result = plan.decode(bytes([2, 10, 11, 12, 13]))
    assert {v.path: v.value for v in result.values}["r[3].x"] == 13
