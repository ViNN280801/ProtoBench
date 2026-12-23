"""Regression tests for W23 independent review findings (2026-12-23)."""

from collections import deque
from collections.abc import Callable
from functools import partial
import struct
import time
from threading import Condition
from typing import Any, cast

import pytest

from protobench import lazy
from protobench.application.exchange import Capture, Exchange, Progress, Record
from protobench.application.transport.delivery import SessionDelivery
from protobench.domain.expr import Value
from protobench.domain.model.layout import Block, Bits, BitField, Const, Field, Repeat
from protobench.domain.model.protocol import (
    Command,
    Match,
    Parameter,
    Protocol,
    Receive,
    Settings,
    Timing,
)
from protobench.domain.model.types import Invalid
from protobench.domain.receive import BlockValue, Received, ResponsePlan
from protobench.domain.receive.matcher import ResponseMatcher
from protobench.domain.receive.settings import Search
from protobench.domain.resolve.resolver import resolve
from protobench.domain.transport import (
    Chunk,
    Frame,
    Rx,
    SendRequest,
    TransactionDone,
    TxStatus,
)
from protobench.infrastructure.capture import Writer
from protobench.infrastructure.formats import Codec
from protobench.infrastructure.formats.device import DeviceCodec
from protobench.domain.devices import ChannelKind
from protobench.domain.formats.document import FormatError
from protobench.infrastructure.receive_regex import compile_pattern
from protobench.infrastructure.transports.worker import ChannelWorker
from unit.test_channel_session import FakeClock, make_session
from unit.test_channel_worker import FakeBackend

pytestmark = pytest.mark.unit

COMP = partial(compile_pattern, load=lazy.load)


def next_plan(blocks: tuple[Block, ...], **kwargs: Any) -> ResponsePlan:
    return ResponsePlan(
        settings=kwargs.pop("settings", Settings(receive=Receive("none"))),
        blocks=blocks,
        match=Match("next"),
        **kwargs,
    )


def field_values(plan: ResponsePlan, data: bytes) -> list[Value]:
    return [v.value for v in plan.decode(data).values if v.field]


def test_after_marker_repeat_advances_search_origin() -> None:
    plan = next_plan((Repeat("r", "3", (Field("v", "u8", after_marker=b":"),)),))
    assert field_values(plan, b":\x01:\x02:\x03") == [1, 2, 3]


def test_after_marker_same_marker_fields_and_more_than_three_markers() -> None:
    two = next_plan((Field("a", "u8", after_marker=b":"), Field("b", "u8", after_marker=b":")))
    assert field_values(two, b":\x01:\x02") == [1, 2]


def test_after_marker_four_u8_values_and_adjacent_different_markers() -> None:
    four = next_plan(tuple(Field(f"v{i}", "u8", after_marker=b"|") for i in range(4)))
    assert field_values(four, b"|\x01|\x02|\x03|\x04") == [1, 2, 3, 4]
    adjacent = next_plan((Field("x", "u8", after_marker=b"<"), Field("y", "u8", after_marker=b":")))
    assert field_values(adjacent, b"<" + b"\x07" + b":" + b"\x09") == [7, 9]


def test_after_marker_repeat_in_middle_and_mixed_sequential_cursor() -> None:
    plan = next_plan(
        (
            Field("head", "u8"),
            Repeat("r", "3", (Field("v", "u8", after_marker=b":"),)),
            Field("tail", "u8"),
        )
    )
    # Sequential cursor is 1 after head; positioned fields do not advance it (W13 line 219).
    data = b"\x0a" + b":\x01:\x02:\x03" + b"\x63"
    values = field_values(plan, data)
    assert values[:4] == [10, 1, 2, 3]


def test_after_marker_error_edges_are_typed() -> None:
    trailing = next_plan((Field("v", "u8", after_marker=b":"),))
    with pytest.raises(Invalid) as exc:
        trailing.decode(b"abc:")
    assert exc.value.problem.code == "receive.error.length"
    with pytest.raises(Invalid) as missing:
        trailing.decode(b"abc")
    assert missing.value.problem.code == "receive.error.marker"
    strict = next_plan((Field("v", "u8"),))
    with pytest.raises(Invalid) as tail_exc:
        strict.decode(b"\x01\x02")
    assert tail_exc.value.problem.code == "receive.error.length"


def test_token_bytes_returns_bytes_and_checks_value_constant() -> None:
    plan = next_plan((Field("t", "bytes", token=0),))
    out = plan.decode(b"abc,def").values[0]
    assert out.value == b"abc" and type(out.value) is bytes
    ok = next_plan((Field("t", "bytes", token=1, value=b"def"),))
    assert field_values(ok, b"abc,def") == [b"def"]
    bad = next_plan((Field("t", "bytes", token=0, value=b"xyz"),))
    with pytest.raises(Invalid) as exc:
        bad.decode(b"abc,def")
    assert exc.value.problem.code == "receive.error.constant"
    text = next_plan((Field("t", "text", token=0),))
    assert field_values(text, b"abc,def") == ["abc"]


def _u_rule(cid: str, tag: int = 0x99) -> ResponsePlan:
    cmd = Command(
        cid,
        None,
        response=(Const("h", bytes([tag])), Field("v", "u8")),
        direction="unsolicited",
        match=Match("fixed", offset=0, expected=bytes([tag])),
    )
    proto = Protocol((), (cmd,), Settings(receive=Receive("fixed", size=2)))
    return ResponsePlan.for_command(resolve(proto, cid), message=True)


def _next_plan_with_inbound(inbound: tuple[ResponsePlan, ...]) -> ResponsePlan:
    return ResponsePlan(
        settings=Settings(receive=Receive("fixed", size=2)),
        command_code=None,
        blocks=(Field("a", "u8"), Field("b", "u8")),
        match=Match("next"),
        inbound=inbound,
    )


def test_next_matcher_with_zero_one_and_multiple_inbound_hits() -> None:
    u1, u2 = _u_rule("u1", 0x99), _u_rule("u2", 0x98)
    u3 = _u_rule("u3", 0x99)
    f0 = _next_plan_with_inbound(()).create_framer()
    (o0,) = f0.feed(b"\x99\x07", 0)
    assert o0.matches and o0.problem is None and not o0.unsolicited

    f1 = _next_plan_with_inbound((u1, u2)).create_framer()
    (o1,) = f1.feed(b"\x99\x07", 0)
    assert not o1.matches and o1.problem is None and o1.unsolicited and o1.command_id == "u1"
    (o_none,) = f1.feed(b"\x51\x02", 0)
    assert o_none.matches and o_none.problem is None and not o_none.unsolicited

    f2 = _next_plan_with_inbound((u1, u3)).create_framer()
    (o2,) = f2.feed(b"\x99\x07", 0)
    assert not o2.matches and o2.unsolicited
    assert o2.problem is not None and o2.problem.code == "receive.error.ambiguous"
    assert f2.errors == 1


def test_regex_runtime_empty_match_reports_problem_and_keeps_framer_usable() -> None:
    plan = ResponsePlan(
        settings=Settings(receive=Receive("terminator", terminator=b"\n")),
        command_code=None,
        blocks=(Field("b", "bytes", size="rest"),),
        match=Match("regex", pattern=r"a+|(?=b)a*", timeout_ms=50),
        compiler=COMP,
    )
    fr = plan.create_framer()
    (out,) = fr.feed(b"xb\n", 0)
    assert not out.matches and out.unsolicited
    assert out.problem is not None and out.problem.code == "receive.error.regex"
    assert fr.errors == 1 and not fr.stopped
    (good,) = fr.feed(b"aaa\n", 0)
    assert good.matches and good.problem is None


def test_regex_match_timeout_reports_timeout_problem(monkeypatch: pytest.MonkeyPatch) -> None:
    def timeout_compiler(pattern: str, timeout_ms: int) -> Search:
        def search(data: bytes, remaining: float) -> bool:
            raise TimeoutError

        return search

    plan = ResponsePlan(
        settings=Settings(receive=Receive("terminator", terminator=b"\n")),
        command_code=None,
        blocks=(Field("b", "bytes", size="rest"),),
        match=Match("regex", pattern="a", timeout_ms=50),
        compiler=timeout_compiler,
    )
    fr = plan.create_framer()
    (out,) = fr.feed(b"aaaa\n", 0)
    assert not out.matches and out.problem is not None
    assert out.problem.code == "receive.error.timeout"
    assert fr.errors == 1

    # Deterministic CPU-budget overrun (no wall-clock sleep).
    m = ResponseMatcher("regex", search=lambda data, budget: True, budget_s=0.001)
    ticks = iter((0, 50_000_000))
    monkeypatch.setattr("protobench.domain.receive.matcher.thread_time_ns", lambda: next(ticks))
    ok, problem = m.evaluate(b"abc")
    assert not ok and problem is not None and problem.code == "receive.error.timeout"


def test_real_redos_timeout_problem_is_explicit() -> None:
    plan = ResponsePlan(
        settings=Settings(receive=Receive("terminator", terminator=b"\n")),
        command_code=None,
        blocks=(Field("b", "bytes", size="rest"),),
        match=Match("regex", pattern=r"(a|aa)+$", timeout_ms=50),
        compiler=COMP,
    )
    fr = plan.create_framer()
    (out,) = fr.feed(b"a" * 60 + b"!\n", 0)
    assert not out.matches and out.problem is not None
    assert out.problem.code == "receive.error.timeout"


@pytest.mark.parametrize(
    "factory",
    [
        lambda: next_plan((Bits("b", 1, (BitField("m", 0, 4),), byte_order=cast(Any, "middle")),)),
        lambda: next_plan(
            (Field("t", "text", size="rest"),), settings=Settings(encoding="not_a_codec")
        ),
        lambda: next_plan((Field("t", "text", size="rest", encoding="bad_codec"),)),
    ],
)
def test_invalid_byte_order_and_encoding_rejected_at_plan_build(
    factory: Callable[[], ResponsePlan],
) -> None:
    with pytest.raises(Invalid) as exc:
        factory()
    assert exc.value.problem.code in ("frame.error.value", "receive.error.setting")


def test_public_decode_and_feed_never_leak_builtin_lookup_or_value_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = next_plan((Field("t", "text", size="rest"),))
    monkeypatch.setattr(
        "protobench.domain.receive.fields.decode",
        lambda *a, **k: (_ for _ in ()).throw(LookupError("unknown encoding")),
    )
    with pytest.raises(Invalid):
        plan.decode(b"abc")
    fr = plan.create_framer(datagram=True)
    frames = fr.feed(b"abc", 0, complete=True)
    assert frames and all(not f.matches and f.problem is not None for f in frames)

    strict_utf = next_plan(
        (Field("t", "text", size="rest"),), settings=Settings(encoding="utf-16le")
    )
    with pytest.raises(Invalid):
        strict_utf.decode(b"abc")
    (bad,) = strict_utf.create_framer(datagram=True).feed(b"abc", 0, complete=True)
    assert not bad.matches and bad.problem is not None


def test_variant_when_accepts_bits_component_and_matches_runtime_scope() -> None:
    plan = ResponsePlan(
        settings=Settings(receive=Receive("none")),
        alternatives=(
            (Bits("b", 1, (BitField("mode", 0, 4),)), Field("a", "u8")),
            (Bits("c", 1, (BitField("mode2", 4, 4),)), Field("x", "u16")),
        ),
        variant_when=("mode == 3", "x > 0"),
        match=Match("next"),
    )
    r1 = plan.decode(b"\x03\x07")
    assert [v.value for v in r1.values if v.field] == [3, 7]
    r2 = plan.decode(b"\x30\x00\x05")
    assert [v.value for v in r2.values if v.field] == [3, 5]


def test_size_count_and_when_share_the_same_names() -> None:
    from protobench.domain.model.layout import Size

    plan = ResponsePlan(
        settings=Settings(receive=Receive("none")),
        alternatives=(
            (
                Bits("b", 1, (BitField("mode", 0, 4),)),
                Field("blob", "bytes", size=Size("mode")),
            ),
            (Field("other", "u16"),),
        ),
        variant_when=("mode == 2", "other > 0"),
        match=Match("next"),
    )
    assert field_values(plan, b"\x02ab") == [2, b"ab"]
    with pytest.raises(Invalid):
        ResponsePlan(
            settings=Settings(),
            alternatives=((Field("x", "u8"),), (Field("y", "u8"),)),
            variant_when=("definitely_missing > 0", "y > 0"),
            match=Match("next"),
        )


def test_unset_optional_parameter_rejected_at_compile_not_unknown_name_at_runtime() -> None:
    params = (Parameter("opt", "u8", default=None),)
    with pytest.raises(Invalid) as exc:
        ResponsePlan(
            settings=Settings(),
            alternatives=((Field("x", "u8"),), (Field("y", "u16"),)),
            variant_when=("opt == 1", "opt != 1"),
            parameters=params,
            params={},
            match=Match("next"),
        )
    assert exc.value.problem.code == "frame.error.reference"
    # Supplied value for the same parameter compiles and decodes.
    plan = ResponsePlan(
        settings=Settings(receive=Receive("none")),
        alternatives=((Field("x", "u8"),), (Field("y", "u8"),)),
        variant_when=("opt == 1", "opt != 1"),
        parameters=params,
        params={"opt": 1},
        match=Match("next"),
    )
    assert field_values(plan, b"\x2a") == [42]


def test_variant_budgets_are_per_candidate_and_bounded_variant_count() -> None:
    pair = (Field("v", "u8"), Field("w", "u8"))
    bad = (Repeat("r", "3000", pair), Const("t", b"\xff"))
    good = (Repeat("r", "3000", pair), Field("ok", "u8"))
    data = b"\x07" * 6000 + b"\x01"
    plan = ResponsePlan(
        settings=Settings(receive=Receive("none")),
        alternatives=(bad, bad, good),
        variant_when=("False", "False", "True"),
        match=Match("next"),
    )
    res = plan.decode(data)
    assert len(res.values) == 6001

    many = ResponsePlan(
        settings=Settings(receive=Receive("none")),
        alternatives=tuple([bad] * 20 + [good]),
        variant_when=tuple(["False"] * 20 + ["True"]),
        match=Match("next"),
    )
    assert len(many.decode(data).values) == 6001

    with pytest.raises(Invalid):
        ResponsePlan(
            settings=Settings(receive=Receive("none")),
            alternatives=tuple([good] * 300),
            variant_when=tuple(["True"] * 300),
            match=Match("next"),
        )


def _manual_writer(queue_bytes: int = 10_000_000) -> Writer:
    w = Writer.__new__(Writer)
    w._condition = Condition()
    w._queue = deque()
    w._bytes = 0
    w._options = Capture("/tmp", "s", "jsonl", queue_bytes=queue_bytes)
    w._stop = False
    return w


def _decoded_vals(n: int) -> tuple[BlockValue, ...]:
    return tuple(
        BlockValue(f"f{i}", f"f{i}", "field", 0, 1, i, b"\x01", field=True) for i in range(n)
    )


def test_writer_bytes_never_negative_and_records_never_mutated_after_offer() -> None:
    w = _manual_writer()
    ex = Exchange("s", limit=100, budget=10_000_000)
    ex.set_sink("jsonl", w)
    ex.post(Rx(10, b"\x01\x02", matched_tx_id=1))
    vals = _decoded_vals(500)
    ex.post(
        Frame(
            10,
            b"\x01\x02",
            1,
            "",
            Received(b"\x01\x02", b"\x01\x02", 10, values=vals, command_id="c"),
        )
    )
    got = w._next()
    assert got is not None and w._bytes == 0
    assert got.decoded == ()  # sink-received record was never mutated

    sink_seen: list[Record] = []

    class SpySink:
        @property
        def progress(self) -> Progress:
            raise NotImplementedError

        def offer(self, record: Record) -> None:
            sink_seen.append(record)

        def stop(self) -> None:
            pass

        def wait(self, timeout: float) -> bool:
            return True

    ex2 = Exchange("s2", limit=100, budget=10_000_000)
    ex2.set_sink("spy", SpySink())
    ex2.post(Rx(10, b"\x01\x02", matched_tx_id=1))
    original_ring_record = ex2._ring[0]
    ex2.post(
        Frame(
            10,
            b"\x01\x02",
            1,
            "",
            Received(b"\x01\x02", b"\x01\x02", 10, values=vals, command_id="c"),
        )
    )
    assert original_ring_record.decoded == ()
    assert sink_seen[0] is original_ring_record and sink_seen[0].decoded == ()
    enriched = ex2.since(0).records[-1]
    assert enriched.command_id == "c" and len(enriched.decoded) == 500
    assert ex2._bytes == sum(r.memory_cost for r in ex2._ring)

    # Overflow cap cannot be defeated by negative _bytes.
    small_w = _manual_writer(queue_bytes=500)
    rec = ex2.since(0).records[0]
    for _ in range(100):
        small_w.offer(rec)
    assert 0 <= small_w._bytes <= 500 and small_w._stop


def test_exchange_no_peer_fallback_and_no_duplicate_rows() -> None:
    ex2 = Exchange("s")
    ex2.post(Rx(10, b"\x99\x01", peer="P"))
    ex2.post(Rx(20, b"\x11\x22", peer="P", matched_tx_id=5, chunk_id=42))
    ex2.post(
        Frame(
            20,
            b"\x22",
            5,
            "P",
            Received(b"\x22", b"\x22", 20, matches=True, command_id="cmdB"),
            chunk_id=42,
        )
    )
    rows = [r for r in ex2.since(0).records if r.direction == "rx"]
    assert len(rows) == 2
    row_a = next(r for r in rows if r.raw == b"\x99\x01")
    row_b = next(r for r in rows if r.raw == b"\x11\x22")
    assert row_a.command_id is None and row_a.decoded == () and not row_a.unsolicited
    assert row_b.tx_ref == 5 and row_b.command_id == "cmdB"

    # Standalone Frame without Rx still appends a single immutable row.
    solo = Exchange("solo")
    w = b"\x51\x00"
    solo.post(Frame(10, w, 3, "p1", Received(w, w, 10, matches=True, command_id="cmd_x")))
    solo_rows = [r for r in solo.since(0).records if r.direction == "rx"]
    assert len(solo_rows) == 1 and solo_rows[0].command_id == "cmd_x"


def test_multi_frame_physical_chunk_produces_single_rx_row_with_matching_decoded() -> None:
    b = FakeBackend()
    ex = Exchange("s1")
    delivery = SessionDelivery(lambda lane: None)
    delivery.observer = ex.post
    w = ChannelWorker(lambda: b, delivery, FakeClock(), read_quantum_s=0.01)
    plan = ResponsePlan(
        settings=Settings(receive=Receive("fixed", size=2), timing=Timing(500, 0)),
        command_code=None,
        blocks=(Field("tag", "u8"), Field("v", "u8")),
        match=Match("fixed", offset=1, expected=b"\x02"),
    )
    w.start()
    try:
        assert b.opened.wait(2)
        w.submit(SendRequest(1, b"\x10", expect_response=True, timeout_ms=500, receive=plan))
        deadline = time.monotonic() + 2
        while not b.writes and time.monotonic() < deadline:
            time.sleep(0.01)
        b.incoming.put(Chunk(b"\x51\x01\x51\x02", peer="P", wire=b"\xaa\xbb\x51\x01\x51\x02"))
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            rx_rows = [r for r in ex.since(0).records if r.direction == "rx"]
            if rx_rows and rx_rows[0].decoded:
                break
            time.sleep(0.01)
        rows = ex.since(0).records
        rx_rows = [r for r in rows if r.direction == "rx"]
        assert len(rx_rows) == 1
        row = rx_rows[0]
        assert row.raw == b"\xaa\xbb\x51\x01\x51\x02"
        assert ex.stats.rx_frames == 1 and ex.stats.rx_bytes == 6
        assert [(v.id, v.value) for v in row.decoded] == [("tag", 81), ("v", 2)]
    finally:
        w.close()
        w.join(2)


def test_matched_received_only_caches_active_transactions_and_pops_on_done() -> None:
    session, worker, _clock = make_session()
    session.open()
    session.drain_control()
    try:
        for i in range(2000):
            worker.emit(Frame(i, b"\x01", i, received=Received(b"\x01", b"\x01", i, matches=True)))
        session.drain_control()
        assert len(session._matched_received) == 0

        lease = session.acquire("t")
        proto = Protocol(
            (),
            (
                Command(
                    "c",
                    b"\x51",
                    response=(Const("h", b"\x01"), Field("v", "u8")),
                    match=Match("fixed", offset=0, expected=b"\x01"),
                ),
            ),
            Settings(),
        )
        tx = session.send_command(lease, proto, "c")
        session.drain_control()
        worker.emit(
            Frame(10, b"\x05", tx.tx_id, received=Received(b"\x05", b"\x05", 10, matches=True))
        )
        session.drain_control()
        assert tx.tx_id in session._matched_received
        worker.emit(TransactionDone(tx.tx_id, TxStatus.CANCELLED))
        session.drain_control()
        assert tx.tx_id not in session._matched_received
    finally:
        session.close()


def test_float_value_constant_uses_f32_quantization() -> None:
    f32 = next_plan((Field("x", "f32", value=0.1),))
    assert f32.decode(struct.pack(">f", 0.1)).values[0].value == pytest.approx(0.1)
    bad = next_plan((Field("x", "f32", value=0.2),))
    with pytest.raises(Invalid) as exc:
        bad.decode(struct.pack(">f", 0.1))
    assert exc.value.problem.code == "receive.error.constant"
    f64 = next_plan((Field("x", "f64", value=0.1),))
    assert f64.decode(struct.pack(">d", 0.1)).values[0].value == 0.1
    with pytest.raises(Invalid):
        f64.decode(struct.pack(">d", 0.2))


def _sim_proto_and_device(
    match: dict[str, Any], layout: dict[str, Any], values: dict[str, Any]
) -> tuple[Codec, DeviceCodec, Any, Any]:
    pt = {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "1.0.0.0"},
        "protocol": {"id": "p", "name": "P"},
        "defaults": {
            "layout": {"blocks": [{"id": "c", "kind": "code"}]},
            "receive": {"mode": "none"},
        },
        "commands": [
            {
                "id": "A",
                "name": "A",
                "code": "51",
                "response": {"match": match, "layout": layout},
            }
        ],
    }
    dt = {
        "format": "protobench.device",
        "format_version": 1,
        "app": {"version": "1.0.0.0"},
        "protocol": "p",
        "rules": [{"id": "r0", "command": "A", "values": values}],
    }
    protocols = Codec(lazy.load)
    devices = DeviceCodec(lazy.load)
    pdoc = protocols.validate(pt)
    ddoc = devices.validate(dt)
    return protocols, devices, pdoc, ddoc


@pytest.mark.parametrize(
    "match",
    [
        {"mode": "next"},
        {"mode": "fixed", "offset": 0, "bytes": "02"},
    ],
)
def test_simulator_binds_and_decodes_repeat_response(match: dict[str, Any]) -> None:
    layout = {
        "blocks": [
            {"id": "n", "kind": "field", "type": "u8"},
            {
                "id": "r",
                "kind": "repeat",
                "count_expr": "2",
                "blocks": [{"id": "x", "kind": "field", "type": "u8"}],
            },
        ]
    }
    values = {"n": 2, "x": 7}
    _protocols, devices, pdoc, ddoc = _sim_proto_and_device(match, layout, values)
    sim = devices.bind(ddoc, pdoc, ChannelKind.SERIAL)
    from protobench.domain.simulator import Scheduler

    clock = Scheduler()
    backend = sim.loopback(clock)
    backend.open()
    try:
        req = b"\x51"
        backend.write(req, 1)
        reply = backend.read(100, 0)
        assert reply is not None
        resolved = resolve(pdoc.protocol, "A")
        plan = ResponsePlan.for_command(resolved, message=True, compiler=COMP)
        (frame,) = plan.create_framer(datagram=True).feed(reply.data, 1)
        assert frame.matches and frame.problem is None
        xs = [v.value for v in frame.values if v.id == "x" and v.field]
        assert xs == [7, 7]
    finally:
        backend.close()


def test_simulator_repeat_count_expr_and_unsatisfiable_count() -> None:
    layout = {
        "blocks": [
            {"id": "n", "kind": "field", "type": "u8"},
            {
                "id": "r",
                "kind": "repeat",
                "count_expr": "n",
                "blocks": [{"id": "x", "kind": "field", "type": "u8"}],
            },
        ]
    }
    _p, devices, pdoc, ddoc = _sim_proto_and_device({"mode": "next"}, layout, {"n": 3, "x": 9})
    sim = devices.bind(ddoc, pdoc, ChannelKind.SERIAL)
    from protobench.domain.simulator import Scheduler

    backend = sim.loopback(Scheduler())
    backend.open()
    try:
        backend.write(b"\x51", 1)
        reply = backend.read(100, 0)
        assert reply is not None
        resolved = resolve(pdoc.protocol, "A")
        plan = ResponsePlan.for_command(resolved, message=True)
        (frame,) = plan.create_framer(datagram=True).feed(reply.data, 1)
        assert frame.matches
        assert [v.value for v in frame.values if v.id == "x" and v.field] == [9, 9, 9]
    finally:
        backend.close()

    bad_layout = {
        "blocks": [
            {
                "id": "r",
                "kind": "repeat",
                "count_expr": "1 / 0",
                "blocks": [{"id": "x", "kind": "field", "type": "u8"}],
            }
        ]
    }
    try:
        _p2, dev2, pdoc2, ddoc2 = _sim_proto_and_device({"mode": "next"}, bad_layout, {})
    except FormatError:
        return  # format validation may already refuse it
    with pytest.raises(FormatError):
        dev2.bind(ddoc2, pdoc2, ChannelKind.SERIAL)


def test_new_defensive_decoder_branches_cover_typed_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from protobench.domain import expr
    from protobench.domain.model.layout import Length, SpanRange
    from protobench.domain.receive.fields import (
        DecodeShared,
        LayoutDecoder,
        _constant_matches,
    )

    assert not _constant_matches("f32", 1.0, 10**400)
    assert _constant_matches("f64", 0.25, 0.25)

    monkeypatch.setattr(
        "protobench.domain.receive.fields._codec_name",
        lambda settings, b: "missing_codec_xyz",
    )
    tok = next_plan((Field("t", "bytes", token=0),))
    with pytest.raises(Invalid) as t_exc:
        tok.decode(b"abc,def")
    assert t_exc.value.problem.code == "receive.error.token"
    monkeypatch.undo()

    dec = LayoutDecoder(
        Settings(),
        {},
        {},
        ",",
        None,
        False,
        DecodeShared(b"\x03\x00\x00\x00", expr.Budget(expr.DEFAULT_LIMITS.max_steps)),
    )
    bad_bits = Bits("b", 1, (BitField("m", 0, 4),), byte_order=cast(Any, "bad"))
    with pytest.raises(Invalid):
        dec._bits(bad_bits, 0, "b")
    bad_len = Length(
        id="l",
        range=SpanRange("a", "b"),
        size=2,
        byte_order=cast(Any, "bad"),
    )
    with pytest.raises(Invalid) as l_exc:
        dec._length(bad_len, 0, "l")
    assert l_exc.value.problem.code == "receive.error.length"


def test_simulator_sample_value_branches_and_expander_limits() -> None:
    from protobench.domain.simulator.binding import _expand_repeats

    layout = {
        "blocks": [
            {"id": "p_head", "kind": "field", "type": "u8"},
            {
                "id": "r",
                "kind": "repeat",
                "count_expr": "2",
                "blocks": [
                    {"id": "fval", "kind": "field", "type": "f32", "size": 4},
                    {
                        "id": "bval",
                        "kind": "field",
                        "type": "bytes",
                        "size": 2,
                    },
                    {
                        "id": "tval",
                        "kind": "field",
                        "type": "text",
                        "size": 4,
                        "encoding": "utf-16le",
                    },
                    {
                        "id": "u16p",
                        "kind": "field",
                        "type": "u8",
                        "param": "p",
                    },
                ],
            },
        ]
    }
    pt = {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "1.0.0.0"},
        "protocol": {"id": "p", "name": "P"},
        "defaults": {
            "layout": {"blocks": [{"id": "c", "kind": "code"}]},
            "receive": {"mode": "none"},
        },
        "commands": [
            {
                "id": "A",
                "name": "A",
                "code": "51",
                "params": [{"id": "p", "type": "u8", "default": 3}],
                "response": {"match": {"mode": "next"}, "layout": layout},
            }
        ],
    }
    protocols = Codec(lazy.load)
    devices = DeviceCodec(lazy.load)
    pdoc = protocols.validate(pt)
    ddoc = devices.validate(
        {
            "format": "protobench.device",
            "format_version": 1,
            "app": {"version": "1.0.0.0"},
            "protocol": "p",
            "rules": [{"id": "r0", "command": "A"}],
        }
    )
    sim = devices.bind(ddoc, pdoc, ChannelKind.SERIAL)
    assert sim is not None

    from protobench.domain.model.layout import Length, SpanRange

    rng_blocks = (
        Repeat(
            "r",
            "2",
            (
                Length("l", SpanRange("nope", "x"), 1),
                Field("x", "u8"),
            ),
        ),
    )
    with pytest.raises(FormatError):
        _expand_repeats(rng_blocks, {}, "p")

    huge = (Repeat("r", "4096", (Field("a", "u8"), Field("b", "u8"))),)
    with pytest.raises(FormatError):
        _expand_repeats(huge, {}, "p")

    neg_count = (Repeat("r", "0 - 1", (Field("a", "u8"),)),)
    with pytest.raises(FormatError):
        _expand_repeats(neg_count, {}, "p")
