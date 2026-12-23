"""Extra contract and branch edges for W23 response decode, framer and ambient session paths."""

from collections.abc import Callable, Iterable
from functools import partial
import time

import pytest

from protobench import lazy
from protobench.application.exchange import Exchange
from protobench.application.transport.delivery import SessionDelivery
from protobench.domain.model.layout import (
    Bits,
    BitField,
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
)
from protobench.domain.expr import Value
from protobench.domain.model.types import Invalid
from protobench.domain.receive import BlockValue, Received, ResponsePlan
from protobench.domain.receive.settings import Compiler
from protobench.domain.resolve.resolver import resolve
from protobench.domain.transport import Chunk, Frame
from protobench.domain.model.protocol import Escaping
from protobench.infrastructure.receive_regex import compile_pattern
from protobench.infrastructure.transports.worker import ChannelWorker
from unit.test_channel_session import FakeClock
from unit.test_channel_worker import FakeBackend, wait_for

pytestmark = pytest.mark.unit


def comp() -> Compiler:
    return partial(compile_pattern, load=lazy.load)


def values_map(items: Iterable[BlockValue]) -> dict[str, Value]:
    return {v.id: v.value for v in items if v.field}


def test_transmit_builder_and_payload_refuse_repeat_blocks() -> None:
    from protobench.domain.frame.builder import build

    rep = Repeat("r", count_expr="1", blocks=(Field("x", "u8"),))
    proto_layout = Protocol(
        (Code("code"), rep),
        (Command("c", b"\x01"),),
        Settings(receive=Receive("none")),
    )
    res1 = resolve(proto_layout, "c")
    built1 = build(res1)
    assert built1.issues and not built1.wire

    cmd = Command("c", b"\x01", payload=(rep,))
    proto_slot = Protocol(
        (Code("code"), Payload("slot")),
        (cmd,),
        Settings(receive=Receive("none")),
    )
    res2 = resolve(proto_slot, "c")
    assert any(i.code == "frame.error.payload" for i in res2.issues)
    assert build(res2).issues


def test_exchange_frame_without_rx_appends_once_and_tracks_memory() -> None:
    log = Exchange("s", limit=10, budget=100_000)
    w = b"\x51\x00\x01"
    rv = Received(
        w,
        w,
        10,
        matches=True,
        values=(),
        command_id="cmd_x",
        unsolicited=False,
    )
    log.post(Frame(10, w, 3, "peer1", rv))
    rx_rows = [r for r in log.since(0).records if r.direction == "rx"]
    assert len(rx_rows) == 1 and rx_rows[0].command_id == "cmd_x" and rx_rows[0].tx_ref == 3
    assert rx_rows[0].memory_cost > len(w)

    # Different last tx_ref forces the append fallback instead of enrichment.
    w2 = b"\x51\x00\x02"
    rv2 = Received(w2, w2, 20, matches=True, values=(), command_id="cmd_y")
    log.post(Frame(20, w2, 4, "peer1", rv2))
    assert len([r for r in log.since(0).records if r.direction == "rx"]) == 2

    # Tiny budget evicts and keeps memory accounting consistent.
    small = Exchange("tiny", limit=10, budget=100)
    for i in range(5):
        wi = bytes([i, 2, 3])
        small.post(Frame(i, wi, None, "", Received(wi, wi, i, values=(), unsolicited=True)))
    assert small.since(0).lost >= 1


def test_framer_ambiguous_inbound_and_framing_and_primary_problems() -> None:
    def u_rule(cid: str) -> ResponsePlan:
        cmd = Command(
            cid,
            None,
            response=(Const("h", b"\x99"), Field("v", "u8")),
            direction="unsolicited",
            match=Match("fixed", offset=0, expected=b"\x99"),
        )
        return ResponsePlan.for_command(
            resolve(Protocol((), (cmd,), Settings(receive=Receive("fixed", size=2))), cid),
            compiler=comp(),
            message=True,
        )

    u1, u2 = u_rule("u1"), u_rule("u2")
    primary = ResponsePlan(
        settings=Settings(receive=Receive("fixed", size=2)),
        command_code=None,
        blocks=(Const("h", b"\xaa"), Field("x", "u8")),
        match=Match("fixed", offset=0, expected=b"\xaa"),
        inbound=(u1, u2),
    )
    framer = primary.create_framer()
    (f,) = framer.feed(b"\x99\x01", 0)
    assert f.problem is not None and f.problem.code == "receive.error.ambiguous"
    assert not f.matches and framer.errors == 1

    # Framing/unescape error takes precedence and never matches.
    slip = ResponsePlan(
        settings=Settings(
            receive=Receive("terminator", terminator=b"\xc0"), escaping=Escaping(True, "slip")
        ),
        blocks=(Field("b", "bytes", size="rest"),),
        match=Match("next"),
    )
    sf = slip.create_framer()
    (s,) = sf.feed(b"\xdb\x01\xc0", 1)
    assert s.problem is not None and not s.matches and sf.errors == 1

    # Primary layout failure with zero inbound hits keeps the primary problem.
    solo = ResponsePlan(
        settings=Settings(receive=Receive("fixed", size=2)),
        blocks=(Const("h", b"\xaa"), Field("x", "u8")),
        match=Match("next"),
    )
    af = solo.create_framer()
    (bad,) = af.feed(b"\xbb\x01", 0)
    assert bad.problem is not None and bad.unsolicited and af.errors == 1


def test_plan_misc_branches_and_static_refusals() -> None:
    param_default = Command(
        "c",
        b"\x01",
        params=(Parameter("p", "u8", default=5),),
        response=(Field("p_echo", "u8"), Field("rest", "u8")),
        match=Match("param", offset=0, param="p"),
    )
    plan = ResponsePlan.for_command(resolve(Protocol((), (param_default,), Settings()), "c"))
    assert plan.matches(b"\x05\x00") and not plan.matches(b"\x06\x00")

    # Literal 0 repeat consumes nothing.
    rep0 = ResponsePlan(
        settings=Settings(),
        blocks=(Repeat("r", count_expr="0", blocks=(Field("x", "u8"),)), Field("last", "u8")),
        match=Match("next"),
    )
    assert values_map(rep0.decode(b"\x2a").values) == {"last": 0x2A}

    # Computed Size under hex_upper doubles represented byte width.
    hex_size = ResponsePlan(
        settings=Settings(),
        blocks=(
            Field("n", "u8"),
            Field("blob", "bytes", size=Size("n"), representation="hex_upper"),
        ),
        match=Match("next"),
    )
    assert values_map(hex_size.decode(b"\x02A500").values)["blob"] == b"\xa5\x00"

    # Non-token text_parse on ascii and bytes fields.
    t_int = ResponsePlan(
        settings=Settings(),
        blocks=(Field("v", "ascii", size=5, text_parse="int", scale=2),),
        match=Match("next"),
    )
    assert values_map(t_int.decode(b"+0012").values) == {"v": 24}
    t_flt = ResponsePlan(
        settings=Settings(),
        blocks=(Field("f", "bytes", size=4, text_parse="float"),),
        match=Match("next"),
    )
    assert values_map(t_flt.decode(b"1.25").values) == {"f": 1.25}
    for raw, field in (
        (b"1" * 65, Field("v", "text", token=0, text_parse="int")),
        (("1" * 129).encode(), Field("v", "text", token=0, text_parse="float")),
    ):
        tp = ResponsePlan(settings=Settings(), blocks=(field,), match=Match("next"))
        with pytest.raises(Invalid):
            tp.decode(raw)
    overflow_int = ResponsePlan(
        settings=Settings(),
        blocks=(Field("v", "text", token=0, text_parse="int"),),
        match=Match("next"),
    )
    with pytest.raises(Invalid):
        overflow_int.decode(b"99999999999999999999999999")

    # Bits with hex_upper representation.
    bits = ResponsePlan(
        settings=Settings(),
        blocks=(
            Bits(
                "flags",
                1,
                (BitField("lo", 0, 4), BitField("hi", 4, 4)),
                representation="hex_upper",
            ),
        ),
        match=Match("next"),
    )
    bv = values_map(bits.decode(b"2A").values)
    assert bv == {"lo": 10, "hi": 2}

    # Optional trailing var and await_mode combinations.
    no_reply_blocks = ResponsePlan(
        settings=Settings(),
        blocks=(Field("x", "u8"),),
        await_mode="none",
        match=Match("next"),
    )
    assert not no_reply_blocks.await_response and no_reply_blocks.can_open_request
    empty_no_reply = ResponsePlan(settings=Settings(), await_mode="none", match=Match("next"))
    assert not empty_no_reply.await_response
    with pytest.raises(Invalid):
        empty_no_reply.decode(b"")
    assert not empty_no_reply.matches(b"")

    # Ambient with explicit blocks and inbound validation.
    u_cmd = Command(
        "u",
        None,
        response=(Const("h", b"\x99"), Field("v", "u8")),
        direction="unsolicited",
        match=Match("fixed", offset=0, expected=b"\x99"),
    )
    u_plan = ResponsePlan.for_command(
        resolve(Protocol((), (u_cmd,), Settings(receive=Receive("fixed", size=2))), "u")
    )
    amb = ResponsePlan.for_ambient(
        Settings(receive=Receive("fixed", size=2)),
        [u_plan],
        blocks=(Field("a", "u8"), Field("b", "u8")),
        compiler=comp(),
    )
    assert not amb.await_response and not amb.can_open_request
    with pytest.raises(Invalid):
        ResponsePlan.for_ambient(Settings(), [_make_next_plan()])

    invalid_specs: list[Callable[[], ResponsePlan]] = [
        lambda: ResponsePlan(
            settings=Settings(),
            blocks=(Field("a", "u8"),),
            match=Match("regex", pattern="a", timeout_ms=10),
        ),
        lambda: ResponsePlan(
            settings=Settings(),
            blocks=(Field("a", "u8"),),
            match=Match("regex", pattern="a" * 1025, timeout_ms=10),
            compiler=comp(),
        ),
        lambda: ResponsePlan(
            settings=Settings(),
            blocks=(Field("a", "u8"),),
            match=Match("regex", pattern="a", timeout_ms=0),
            compiler=comp(),
        ),
        lambda: ResponsePlan(
            settings=Settings(),
            command_code=b"\x01",
            blocks=(Code("a"), Code("b")),
            match=Match("echo"),
        ),
        lambda: ResponsePlan(
            settings=Settings(),
            blocks=(Field("a", "u8"),),
            direction="unsolicited",
            match=Match("next"),
        ),
        lambda: ResponsePlan(
            settings=Settings(), blocks=(Field("a", "u8"),), direction="bad", match=Match("next")
        ),
        lambda: ResponsePlan(
            settings=Settings(), blocks=(Field("a", "u8"),), await_mode="bad", match=Match("next")
        ),
        lambda: ResponsePlan(settings=Settings(byte_order="mid"), blocks=(Field("a", "u8"),)),  # type: ignore[arg-type]
        lambda: ResponsePlan(
            settings=Settings(), blocks=(Field("a", "u8"),), separator="", match=Match("next")
        ),
        lambda: ResponsePlan(
            settings=Settings(),
            command_code=b"\x01",
            blocks=(),
            match=Match("next"),
            variant_ids=("only_one",),
            alternatives=((Field("a", "u8"),), (Field("b", "u8"),)),
        ),
        lambda: ResponsePlan(
            settings=Settings(),
            blocks=(Length("l", SpanRange("missing", "b"), 1), Field("b", "u8")),
            match=Match("next"),
        ),
        lambda: ResponsePlan(
            settings=Settings(),
            blocks=(Field("a", "u8"), Field("b", "u8"), Length("l", SpanRange("b", "a"), 1)),
            match=Match("next"),
        ),
        lambda: ResponsePlan(
            settings=Settings(),
            blocks=(Checksum("s", SpanRange("s", "s"), "XOR"),),
            match=Match("next"),
        ),
        lambda: ResponsePlan(
            settings=Settings(),
            blocks=(Bits("b", 1, (BitField("a", 0, 4), BitField("c", 1, 4))),),
            match=Match("next"),
        ),
        lambda: ResponsePlan(
            settings=Settings(), blocks=(Field("x", "u8", size="rest"),), match=Match("next")
        ),
    ]
    for build_bad in invalid_specs:
        with pytest.raises(Invalid):
            bad_plan = build_bad()
            bad_plan.decode(b"\x01\x02")


def _make_next_plan() -> ResponsePlan:
    from protobench.domain.model.protocol import Command, Protocol

    cmd = Command("n", None, response=(Field("x", "u8"),), match=Match("next"))
    return ResponsePlan.for_command(
        resolve(Protocol((), (cmd,), Settings(receive=Receive("fixed", size=1))), "n")
    )


def test_ambient_peer_cap_and_reconnect_clears_partial_state() -> None:
    b1, b2 = FakeBackend(), FakeBackend()
    queue_backends = [b1, b2]

    def backend_factory() -> FakeBackend:
        return queue_backends.pop(0) if queue_backends else FakeBackend()

    clock = FakeClock()
    delivery = SessionDelivery(lambda _lane: None)
    events: list[object] = []
    worker = ChannelWorker(backend_factory, delivery, clock, read_quantum_s=0.005)
    u = ResponsePlan.for_command(
        resolve(
            Protocol(
                (),
                (
                    Command(
                        "u",
                        None,
                        response=(Const("h", b"\x99"), Field("m", "u8"), Field("w", "u8")),
                        direction="unsolicited",
                        match=Match("fixed", offset=0, expected=b"\x99"),
                    ),
                ),
                Settings(receive=Receive("fixed", size=3)),
            ),
            "u",
        ),
        compiler=comp(),
    )
    ambient = ResponsePlan.for_ambient(Settings(receive=Receive("fixed", size=3)), [u])
    worker.set_inbound(ambient)
    worker.start()
    try:
        wait_for(delivery, events, lambda: b1.opened.is_set())
        b1.incoming.put(Chunk(b"\x99\x63"))  # partial frame on old connection
        time.sleep(0.02)
        worker.reconnect()
        wait_for(delivery, events, lambda: b2.opened.is_set() and b1.closed.is_set())
        b2.incoming.put(Chunk(b"\x99\x02\x07"))  # complete fresh frame on new connection
        wait_for(
            delivery,
            events,
            lambda: any(
                isinstance(e, Frame) and e.received is not None and e.received.command_id == "u"
                for e in events
            ),
        )
        decoded_frames = [
            e
            for e in events
            if isinstance(e, Frame) and e.received is not None and e.received.command_id == "u"
        ]
        assert decoded_frames[0].received is not None
        assert decoded_frames[0].received.logical == b"\x99\x02\x07"
        assert values_map(decoded_frames[0].received.values)["m"] == 2

        # Many distinct peers stay bounded by MAX_GROUP_INPUTS.
        for i in range(70):
            b2.incoming.put(Chunk(b"\x99\x01\x02", peer=f"peer-{i:03d}"))
        wait_for(
            delivery,
            events,
            lambda: sum(1 for e in events if isinstance(e, Frame)) >= 70,
        )
        assert len(worker._ambient_inputs) <= 64
    finally:
        worker.close()
        assert worker.join(2.0)


def test_idle_gap_ambient_emits_on_poll_deadline() -> None:
    b = FakeBackend()
    clock = FakeClock()
    delivery = SessionDelivery(lambda _lane: None)
    events: list[object] = []
    worker = ChannelWorker(lambda: b, delivery, clock, read_quantum_s=0.005)
    u = ResponsePlan.for_command(
        resolve(
            Protocol(
                (),
                (
                    Command(
                        "u",
                        None,
                        response=(Const("h", b"\x99"), Field("m", "u8")),
                        direction="unsolicited",
                        match=Match("fixed", offset=0, expected=b"\x99"),
                    ),
                ),
                Settings(receive=Receive("idle", gap_ms=10)),
            ),
            "u",
        ),
        compiler=comp(),
    )
    ambient = ResponsePlan.for_ambient(Settings(receive=Receive("idle", gap_ms=10)), [u])
    worker.set_inbound(ambient)
    worker.start()
    try:
        wait_for(delivery, events, lambda: b.opened.is_set())
        b.incoming.put(Chunk(b"\x99\x05"))
        time.sleep(0.03)
        clock.now = 50_000_000  # past 10 ms idle gap from t=0
        wait_for(
            delivery,
            events,
            lambda: any(isinstance(e, Frame) and e.data == b"\x99\x05" for e in events),
        )
    finally:
        worker.close()
        assert worker.join(2.0)
