"""Focused branch coverage for W23 response plans, decoder, matcher and session guards."""

from collections.abc import Mapping
from dataclasses import replace
from typing import Any, cast

import pytest

from protobench import lazy
from protobench.application.transport.lease import Lease
from protobench.application.transport.session import (
    EventKind,
    SessionStateError,
    Transaction,
    event_kind,
)
from protobench.domain.devices import ChannelKind
from protobench.domain.model.layout import (
    BitField,
    Bits,
    Checksum,
    Code,
    Const,
    Field,
    Length,
    Payload,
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
from protobench.domain.receive import Received, ResponsePlan
from protobench.domain.receive.matcher import ResponseMatcher
from protobench.domain.resolve.resolver import resolve
from protobench.domain.simulator import Scheduler
from protobench.domain.transport import (
    ControlEvent,
    ControlKind,
    ControlOp,
    Frame,
    SessionClosed,
    TransactionDone,
    TxStatus,
)
from protobench.domain.validation import issue
from protobench.infrastructure.formats import Codec, FormatError
from protobench.infrastructure.formats.device import DeviceCodec
from unit.test_channel_session import make_session
from unit.test_response_fields import plan_for
from unit.test_sim_response_binding import proto_tree

pytestmark = pytest.mark.unit


def direct_plan(**overrides: Any) -> ResponsePlan:
    base: dict[str, Any] = {
        "settings": Settings(receive=Receive("none")),
        "command_id": "c",
        "command_code": None,
        "blocks": None,
        "match": Match("next"),
    }
    base.update(overrides)
    return ResponsePlan(**base)


def values(plan: ResponsePlan, data: bytes) -> Mapping[str, object]:
    return {v.path: v.value for v in plan.decode(data).values if v.field}


def test_matcher_unknown_mode_and_regex_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    assert not ResponseMatcher("other").matches(b"\x01")
    assert not ResponseMatcher("regex").matches(b"\x01")
    assert ResponseMatcher("next").matches(b"")

    def timeout_search(data: bytes, budget: float) -> bool:
        raise TimeoutError

    def invalid_search(data: bytes, budget: float) -> bool:
        raise Invalid(issue("receive.error.regex", "x"))

    assert not ResponseMatcher("regex", search=timeout_search).matches(b"abc")
    assert not ResponseMatcher("regex", search=invalid_search).matches(b"abc")

    clock = iter((0, 10_000_000))
    monkeypatch.setattr("protobench.domain.receive.matcher.thread_time_ns", lambda: next(clock))
    slow = ResponseMatcher("regex", search=lambda data, budget: True, budget_s=0.001)
    assert not slow.matches(b"abc")


def test_static_field_and_bits_validation_rejections() -> None:
    bad_fields = (
        Field("x", "not_a_type"),
        Field("x", "u8", byte_order=cast("Any", "middle")),
        Field("x", "u8", representation="weird"),
        Field("x", "u8", token=0),
        Field("x", "text", token=0, size=2),
        Field("x", "text", token=-1),
        Field("x", "u8", text_parse="int"),
        Field("x", "text", text_parse=cast("Any", "bool")),
        Field("x", "u8", unit="u" * 129),
        Field("x", "u8", unit=cast("Any", 12)),
        Field("x", "u8", size=0),
        Field("x", "u8", size=-3),
        Field("x", "text", offset=0),
        Field("x", "u8", offset=-1),
        Field("x", "u8", after_marker=b""),
    )
    for field in bad_fields:
        with pytest.raises(Invalid):
            plan_for((field,))

    with pytest.raises(Invalid):
        plan_for((Field("x", "u8", scale=cast("Any", "nan")),))
    with pytest.raises(Invalid):
        plan_for((Bits("b", 1, (BitField("a", 0, 2), BitField("b", 1, 2))),))
    for bits in (
        Bits("b", 0, ()),
        Bits("b", cast("Any", True), ()),
        Bits("b", 1, (BitField("a", 0, 0),)),
        Bits("b", 1, (BitField("a", 7, 2),)),
        Bits("b", 1, (BitField("a", 8, 1),)),
    ):
        with pytest.raises(Invalid):
            plan_for((bits,))


def test_static_special_range_and_order_validation() -> None:
    with pytest.raises(Invalid):
        plan_for((Const("k", b"\x01", representation="bad"),))
    with pytest.raises(Invalid):
        plan_for((Const("k", b"x" * 65537),))
    with pytest.raises(Invalid):
        plan_for((Code("c"),), command_code=None, match=Match("next"))
    with pytest.raises(Invalid):
        plan_for((Payload("pl"),))

    length_cases = (
        Length("ln", SpanRange("a", "b"), 3),
        Length("ln", SpanRange("a", "b"), 1, encoding="bad"),
        Length("ln", SpanRange("a", "b"), 1, byte_order=cast("Any", "mid")),
        Length("ln", SpanRange("a", "b"), 1, adjust=cast("Any", True)),
    )
    for ln in length_cases:
        with pytest.raises(Invalid):
            plan_for((ln, Field("a", "u8"), Field("b", "u8")))

    for cs in (
        Checksum("cs", SpanRange("a", "b"), "XOR", form="bad"),
        Checksum("cs", SpanRange("a", "b"), "XOR", byte_order=cast("Any", "mid")),
        Checksum("cs", SpanRange("a", "b"), "NO_SUCH_ALGO"),
    ):
        with pytest.raises(Invalid):
            plan_for((cs, Field("a", "u8"), Field("b", "u8")))

    pair = (Field("a", "u8"), Field("b", "u8"))
    with pytest.raises(Invalid) as missing_ref:
        plan_for((Length("ln", SpanRange("a", "zz"), 1), *pair))
    assert missing_ref.value.problem.code == "frame.error.range"
    with pytest.raises(Invalid) as reversed_range:
        plan_for((Length("ln", SpanRange("b", "a"), 1), *pair))
    assert reversed_range.value.problem.code == "frame.error.range"
    with pytest.raises(Invalid):
        plan_for((Field("a", "u8"), Checksum("cs", SpanRange("a", "cs"), "XOR")))

    with pytest.raises(Invalid):
        plan_for((Field("a", "bytes"), Field("b", "bytes")))
    with pytest.raises(Invalid):
        plan_for((Field("a", "bytes"), Const("z", b"\x00")))


def test_select_layouts_and_table_variant_guards() -> None:
    fixed_u = Match("fixed", expected=b"\x01")
    field_x = (Field("x", "u8"),)
    with pytest.raises(Invalid) as empty_default:
        direct_plan()
    assert empty_default.value.problem.code == "receive.error.setting"
    with pytest.raises(Invalid):
        direct_plan(await_mode="response")
    with pytest.raises(Invalid):
        direct_plan(direction="unsolicited", await_mode="response", match=fixed_u, blocks=field_x)
    with pytest.raises(Invalid):
        direct_plan(blocks=field_x, alternatives=(field_x,), variant_when=("True",))
    with pytest.raises(Invalid):
        direct_plan(alternatives=(field_x,), variant_when=())
    with pytest.raises(Invalid):
        direct_plan(alternatives=(field_x,), variant_when=("True",), variant_ids=("a", "b"))
    with pytest.raises(Invalid):
        direct_plan(blocks=field_x, tables=(Table("t", (1,)), Table("t", (2,))))
    with pytest.raises(Invalid) as bad_table:
        direct_plan(blocks=field_x, error_codes="absent")
    assert bad_table.value.problem.code == "frame.error.table"
    with pytest.raises(Invalid) as bad_inbound:
        plan_for(field_x, inbound=(plan_for(field_x),))
    assert bad_inbound.value.problem.code == "receive.error.match"

    with pytest.raises(Invalid):
        direct_plan(direction="unsolicited", await_mode="none", match=fixed_u)
    unsolicited = direct_plan(
        direction="unsolicited",
        await_mode="none",
        match=fixed_u,
        blocks=(Field("x", "u8"),),
    )
    assert values(unsolicited, b"\x07")["x"] == 7


def test_param_bytes_error_branches() -> None:
    with pytest.raises(Invalid) as bad_value:
        plan_for(
            (Field("x", "u8"),),
            match=Match("param", param="p"),
            params=(Parameter("p", "u8", default="oops"),),
        )
    assert bad_value.value.problem.code == "frame.error.value"
    with pytest.raises(Invalid) as too_far:
        plan_for(
            (Field("x", "u8"),),
            match=Match("param", offset=65535, param="p"),
            params=(Parameter("p", "u16", default=1),),
        )
    assert too_far.value.problem.code == "receive.error.match"
    with pytest.raises(Invalid):
        plan_for((Field("x", "u8"),), match=Match("fixed", expected=b""))

    resolved = resolve(
        Protocol(
            (),
            (Command("c", b"\x51", response=(Field("x", "u8"),)),),
            Settings(receive=Receive("none")),
        ),
        "c",
    )
    broken = replace(resolved, issues=(issue("frame.error.reference", "c"),))
    with pytest.raises(Invalid):
        ResponsePlan.for_command(broken)


def test_decimal_hex_and_length_runtime_errors() -> None:
    int_overflow = plan_for((Field("t", "text", token=0, text_parse="int"),), separator=",")
    with pytest.raises(Invalid) as exc:
        int_overflow.decode(b"18446744073709551616")
    assert exc.value.problem.code is not None

    hex_lower = plan_for((Field("h", "bytes", size=1, representation="hex_upper"),))
    with pytest.raises(Invalid):
        hex_lower.decode(b"ab")
    with pytest.raises(Invalid):
        hex_lower.decode(b"GG")
    hex_ok = plan_for((Field("h", "bytes", size=1, representation="hex_upper"),))
    assert values(hex_ok, b"AB")["h"] == b"\xab"

    ln_plan = plan_for(
        (
            Length("ln", SpanRange("a", "b"), 2, encoding="decimal"),
            Field("a", "u8"),
            Field("b", "u8"),
        )
    )
    with pytest.raises(Invalid) as len_exc:
        ln_plan.decode(b"zz\x01\x02")
    assert len_exc.value.problem.code == "receive.error.length"


def test_size_expr_repeat_limit_and_positioned_repeat_tail() -> None:
    size_expr = plan_for((Field("raw", "bytes", size=Size("1 / 0")),))
    with pytest.raises(Invalid):
        size_expr.decode(b"\x01\x02")
    size_bool = plan_for((Field("raw", "bytes", size=Size("True")),))
    with pytest.raises(Invalid):
        size_bool.decode(b"\x01\x02")

    hex_sized = plan_for((Field("h", "bytes", size=Size("2"), representation="hex_upper"),))
    assert values(hex_sized, b"4142")["h"] == b"AB"

    rest_field = plan_for((Field("raw", "bytes"),))
    assert values(rest_field, b"\x01\x02\x03")["raw"] == b"\x01\x02\x03"

    nested = Repeat("outer", "100", (Repeat("inner", "200", (Field("v", "u8"),)),))
    capped = plan_for((nested,))
    with pytest.raises(Invalid) as cap_exc:
        capped.decode(b"\x01" * 20000)
    assert cap_exc.value.problem.code == "receive.error.limit"

    positioned_repeat = plan_for((Repeat("r", "2", (Field("p", "u8", offset=0),)),))
    assert values(positioned_repeat, b"\x07\x08")["r[0].p"] == 7


def test_tokens_bits_and_param_field_rules() -> None:
    with pytest.raises(Invalid) as tok_range:
        plan_for((Field("t", "text", token=4),)).decode(b"a,b")
    assert tok_range.value.problem.code == "receive.error.token"

    with pytest.raises(Invalid) as tok_encoding:
        plan_for((Field("t", "text", token=0),)).decode(b"\xff")
    assert tok_encoding.value.problem.code == "receive.error.token"

    bad_text = plan_for((Field("b", "bytes", size=2, text_parse="int"),))
    with pytest.raises(Invalid):
        bad_text.decode(b"\xff\xfe")
    good_text = plan_for((Field("b", "bytes", size=2, text_parse="int"),))
    assert values(good_text, b"42")["b"] == 42

    mismatch_param = plan_for(
        (Field("x", "u8", param="p"),), params=(Parameter("p", "u8", default=3),)
    )
    with pytest.raises(Invalid) as mp:
        mismatch_param.decode(b"\x04")
    assert mp.value.problem.code == "receive.error.constant"

    missing_param = plan_for(
        (Field("x", "u8", param="p"),), params=(Parameter("p", "u8", default=None),)
    )
    with pytest.raises(Invalid) as missing:
        missing_param.decode(b"\x03")
    assert missing.value.problem.code == "frame.error.parameter"

    bits_table = plan_for(
        (Bits("b", 1, (BitField("m", 0, 4, table="t"),)),),
        tables=(Table("t", (1, 2)),),
    )
    with pytest.raises(Invalid) as bt:
        bits_table.decode(b"\x05")
    assert bt.value.problem.code == "frame.error.table"


def test_variant_expression_and_bits_name_branches() -> None:
    with pytest.raises(Invalid):
        plan_for(
            None,
            command_code=None,
            alternatives=((Field("x", "u8"),),),
            variant_when=("1 +",),
        )
    bit_plan = plan_for(
        None,
        command_code=None,
        alternatives=(
            (Bits("b", 1, (BitField("m", 0, 4),)),),
            (Field("other", "u8"),),
        ),
        variant_when=("m >= 0", "other > 100"),
    )
    assert [v.value for v in bit_plan.decode(b"\x03").values if v.field] == [3]
    with pytest.raises(Invalid) as unknown_name:
        plan_for(
            None,
            command_code=None,
            alternatives=(
                (Bits("b", 1, (BitField("m", 0, 4),)),),
                (Field("other", "u8"),),
            ),
            variant_when=("missing_component >= 0", "other > 100"),
        )
    assert unknown_name.value.problem.code == "frame.error.reference"

    plan = plan_for((Field("x", "u8"),), command_code=None)
    assert plan.decode(b"\x01") is not None


def test_session_public_state_and_lease_branches() -> None:
    with pytest.raises(TypeError):
        event_kind(cast("ControlEvent", object()))

    session, worker, _clock = make_session()
    session.open()
    session.drain_control()
    with pytest.raises(SessionStateError):
        session.open()

    lease = session.acquire("owner")
    other = Lease(session, "other")
    session.cancel_lease(other)
    session.release_lease(other)

    tx = session.send_raw(lease, b"abc")
    session.cancel_lease(lease)
    session.drain_control()
    assert worker.requests
    tx.apply_done(TransactionDone(tx.tx_id, TxStatus.CANCELLED))
    assert tx.status is TxStatus.CANCELLED and tx.received_at_ns is None

    cancels: list[int] = []
    standalone = Transaction(99, "s1", other, cancels.append)
    standalone.apply_decoded(Received(b"a", b"a", 1, command_id=None))
    seen: list[TxStatus] = []
    standalone.apply_done(TransactionDone(99, TxStatus.SENT, sent_at_ns=1, received_at_ns=2))
    assert standalone.received_at_ns == 2
    standalone.on_done(lambda t: seen.append(t.status))
    standalone.apply_done(TransactionDone(99, TxStatus.TIMEOUT))
    standalone.cancel()
    assert cancels == [] and seen == [TxStatus.SENT]

    session.control(ControlOp(ControlKind.DTR, True))
    session.release_lease(lease)


def test_session_invalid_states_and_frame_cache_cap() -> None:
    fresh, _w, _c = make_session()
    with pytest.raises(SessionStateError):
        fresh.control(ControlOp(ControlKind.DTR, True))
    fresh.reconnect()
    assert fresh.state.value == "opening"
    with pytest.raises(SessionStateError):
        fresh.reconnect()

    session, worker, _clock = make_session()
    session.open()
    session.drain_control()
    frames: list[Frame] = []
    session.subscribe(
        frozenset({EventKind.FRAME}),
        lambda e: frames.append(e) if isinstance(e, Frame) else None,
    )
    for i in range(1025):
        worker.emit(Frame(i, b"x", i, received=Received(b"x", b"x", i)))
    worker.emit(Frame(2000, b"x", None, received=Received(b"x", b"x", 2000)))
    worker.emit(Frame(2001, b"x", 3, received=None))
    worker.emit(SessionClosed())
    session.drain_control()
    assert session.state.value == "closed"
    assert len(frames) == 1027


def test_send_command_build_issues_raise_invalid() -> None:
    session, _worker, _clock = make_session()
    session.open()
    session.drain_control()
    lease = session.acquire("test")
    cmd = Command(
        "needs",
        b"\x01",
        params=(Parameter("p", "u8"),),
        payload=(Field("f", "u8", param="p"),),
        response=(Field("x", "u8"),),
        match=Match("next"),
    )
    proto = Protocol((), (cmd,), Settings(receive=Receive("none")))
    with pytest.raises(Invalid):
        session.send_command(lease, proto, "needs", compiler=None)
    session.release_lease(lease)


def sim_rule_doc(values_map: Mapping[str, object] | None = None, **extra: object) -> dict[str, Any]:
    rule: dict[str, Any] = {"id": "r0", "command": "read", "values": dict(values_map or {})}
    rule.update(extra)
    return {
        "format": "protobench.device",
        "format_version": 1,
        "app": {"version": "1.0.0.0"},
        "protocol": "meter",
        "rules": [rule],
    }


def test_simulator_w23_wrong_checksum_and_failed_candidate() -> None:
    protocols = Codec(lazy.load)
    devices = DeviceCodec(lazy.load)
    blocks: list[dict[str, Any]] = [
        {"id": "c", "kind": "code"},
        {"id": "reading", "kind": "field", "type": "u8"},
        {
            "id": "sum",
            "kind": "checksum",
            "algorithm": "XOR",
            "range": {"from": "c", "to": "reading"},
        },
    ]
    pdoc = protocols.validate(proto_tree({"mode": "fixed", "offset": 0, "bytes": "51"}, blocks))
    ddoc = devices.validate(sim_rule_doc({"reading": 9}, fault="wrong_checksum"))
    sim = devices.bind(ddoc, pdoc, ChannelKind.SERIAL)
    backend = sim.loopback(Scheduler())
    backend.open()
    try:
        assert backend.write(b"Q\x01", 1) == 2
    finally:
        backend.close()

    impossible = protocols.validate(
        proto_tree({"mode": "fixed", "offset": 0, "bytes": "FF"}, blocks)
    )
    with pytest.raises(FormatError):
        devices.bind(ddoc, impossible, ChannelKind.SERIAL)


def test_ascii_token_hex_bits_repeat_code_and_terminator_branches() -> None:
    assert values(plan_for((Field("t", "ascii", token=0),)), b"hi,42")["t"] == "hi"

    hex_bits = plan_for((Bits("b", 1, (BitField("m", 0, 4),), representation="hex_upper"),))
    for bad_hex in (b"GG", b"ab"):
        with pytest.raises(Invalid):
            hex_bits.decode(bad_hex)

    rep_code = plan_for(
        (Repeat("r", "1", (Code("rc"), Field("x", "u8"))),),
        command_code=b"\x51",
    )
    assert rep_code.decode(b"\x51\x07").code == b"\x51"

    term_tokens = plan_for(
        (Field("t", "text", token=1),),
        settings=Settings(receive=Receive("terminator", terminator=b"\r\n")),
    )
    assert values(term_tokens, b"a,b\n")["t"] == "b\n"

    with_sum = plan_for(
        (
            Field("a", "u8"),
            Checksum("cs", SpanRange("a", "a"), "XOR"),
            Field("z", "u8"),
        )
    )
    assert values(with_sum, b"\x03\x03\x09") == {"a": 3, "z": 9}
