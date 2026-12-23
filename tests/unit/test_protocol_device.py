"""Compiled response snapshots on a single virtual clock."""

import pytest

from device_samples import codec, protocol, protocols, scenario, simulate
from protobench.domain.devices import ChannelKind
from protobench.domain.formats.descriptors import Tree
from protobench.domain.receive import Deframer, ReceivePlan
from protobench.domain.resolve.resolver import resolve
from protobench.domain.simulator import Scheduler
from protobench.domain.transport import Chunk
from protobench.infrastructure.formats import FormatError

REQUEST = b"Q\x01"
NORMAL = {"values": {"reading": 42}}
REPLY = b"Q\x00*{\r"


def test_exact_request_and_typed_response_match_while_noise_stays_silent() -> None:
    link = simulate(NORMAL).loopback(Scheduler())
    link.open()
    for request in (b"Q", REQUEST + b"!", b"Q\x02"):
        link.write(request, 1)
        assert link.read(100, 0) is None
    link.write(REQUEST, 1)
    assert link.read(100, 0) == Chunk(REPLY)


def test_state_age_and_expression_are_sampled_without_sleep() -> None:
    sim = simulate(
        {"fault": "silence", "next_state": "busy"},
        {"state": "busy", "fault": "garbage", "garbage": "FF", "delay_ms": 2},
        {
            "state": "busy",
            "after_ms": 5,
            "values_expr": {"reading": "n + 41"},
            "next_state": "start",
        },
        initial_state="start",
    )
    clock = Scheduler()
    link = sim.loopback(clock)
    link.open()
    clock.advance_to(100_000_000)
    link.write(REQUEST, 1)
    assert link.read(10, 0) is None
    link.write(REQUEST, 1)
    assert link.read(10, 0.001) is None
    assert link.read(10, 0.001) == Chunk(b"\xff")
    link.close()
    link.open()
    clock.advance_to(105_000_000)
    link.write(REQUEST, 1)
    assert link.read(10, 0) == Chunk(REPLY)
    link.write(REQUEST, 1)
    assert link.read(10, 0) is None
    sim.device.reset()
    assert sim.device.consumed_count == 0
    link.write(REQUEST, 1)
    assert link.read(10, 0.1) is None


def test_delays_and_link_faults_combine() -> None:
    sim = simulate(
        NORMAL | {"delay_ms": 3, "fault": "flood", "count": 2},
        link={
            "late_ms": 1,
            "stall_until_ms": 5,
            "chunk_size": 3,
            "gap_ms": 2,
            "up_ms": 20,
            "down_ms": 10,
        },
    )
    clock = Scheduler()
    link = sim.loopback(clock)
    link.open()
    link.write(REQUEST, 1)
    assert link.read(10, 0.004) is None
    for _ in range(2):
        assert link.read(10, 0.002) == Chunk(REPLY[:3], False)
        assert link.read(10, 0.002) == Chunk(REPLY[3:])
    assert clock.monotonic_ns() == 11_000_000
    with pytest.raises(ConnectionError):
        link.read(10, 1)


def test_corrupt_checksum_keeps_the_suffix_intact() -> None:
    sim = simulate(NORMAL | {"fault": "wrong_checksum"})
    device = sim.device
    device.consume(REQUEST, 0)
    reply = device.produce(20, 0)
    assert reply is not None and reply == Chunk(b"Q\x00*z\r")
    plan = ReceivePlan.for_command(
        resolve(protocols.validate(protocol()).protocol, "read"), message=True
    )
    (frame,) = Deframer(plan).feed(reply.data, 0)
    assert frame.problem and frame.problem.code == "receive.error.checksum"
    assert not frame.matches


@pytest.mark.parametrize(
    "rule",
    [
        {"command": "missing"},
        {},
        {"values": {"reading": -1}},
        {"values": {"missing": 1}},
        NORMAL | {"params": {"n": 256}},
        NORMAL | {"params": {"bad": 1}},
        {"values_expr": {"reading": "missing"}},
        {"values_expr": {"reading": "1 / 0"}},
        NORMAL | {"values_expr": {"reading": "0"}},
        {"fault": "garbage", "garbage": "abcd"},
    ],
)
def test_bind_refuses_unusable_rules(rule: Tree) -> None:
    with pytest.raises(FormatError):
        simulate(rule)


def test_no_ambiguous_request_or_unrelated_protocol() -> None:
    p = protocols.validate(protocol())
    doc = codec.validate(scenario(NORMAL, digest=p.digest))
    codec.bind(doc, p, ChannelKind.HID)
    for tree in (
        scenario(NORMAL, NORMAL),
        scenario(NORMAL, protocol="wrong"),
        scenario(NORMAL, digest="a" * 64),
    ):
        with pytest.raises(FormatError):
            codec.bind(codec.validate(tree), p, ChannelKind.HID)


def test_stream_resynchronizes_and_clears_fragments_and_pending_replies_on_close() -> None:
    device = simulate(NORMAL, NORMAL | {"params": {"n": 2}}).device
    device.consume_stream(b"xQQ", 0)
    device.consume_stream(b"\x02Q\x01Q", 0)
    assert device.produce(10, 0) == Chunk(REPLY)
    assert device.produce(10, 0) == Chunk(REPLY)
    assert device.produce(10, 0) is None
    device.consume_stream(REQUEST + b"Q", 0)
    device.disconnect()
    device.consume_stream(b"\x01", 0)
    assert device.produce(10, 0) is None


def test_deferred_reply_has_no_effect_early() -> None:
    device = simulate(NORMAL | {"after_ms": 5}).device
    device.consume(REQUEST, 4_999_999)
    assert device.produce(10, 6_000_000) is None
    device.consume(REQUEST, 6_000_000)
    assert device.produce(10, 6_000_000) == Chunk(REPLY)


def test_bit_fields_and_fixed_values_need_no_second_source() -> None:
    p = protocol()
    blocks = p["commands"][0]["response"]["layout"]["blocks"]
    blocks[1] = {
        "id": "reading",
        "kind": "bits",
        "size": 1,
        "fields": [
            {"id": "flag", "offset": 0, "width": 1, "value": 1},
            {"id": "v", "offset": 1, "width": 7},
        ],
    }
    doc = protocols.validate(p)
    device = codec.bind(
        codec.validate(scenario({"values": {"v": 5}})), doc, ChannelKind.SERIAL
    ).device
    device.consume(REQUEST, 0)
    assert device.produce(10, 0) == Chunk(b"Q\x0bZ\r")
    with pytest.raises(FormatError, match="formats.duplicate"):
        codec.bind(codec.validate(scenario({"values": {"flag": 1}})), doc, ChannelKind.SERIAL)


@pytest.mark.parametrize("codes", [("41", "41 42"), ("41", "42 41"), ("41", "42 41 42")])
def test_contained_requests_require_message_boundaries(codes: tuple[str, str]) -> None:
    p = protocol()
    p["commands"] = [
        {"id": key, "name": key, "code": code}
        for key, code in zip(("read", "other"), codes, strict=True)
    ]
    doc = codec.validate(scenario({"fault": "silence"}, {"command": "other", "fault": "silence"}))
    device = codec.bind(doc, protocols.validate(p), ChannelKind.UDP).device
    device.consume(b"A", 0)
    with pytest.raises(FormatError, match="formats.duplicate"):
        device.validate_stream()


@pytest.mark.parametrize("receive", [{"mode": "fixed", "size": 3}, {"mode": "idle", "gap_ms": 3}])
def test_bind_checks_receive_boundaries(receive: Tree) -> None:
    p = protocol()
    p["defaults"]["receive"] = receive
    if receive["mode"] == "idle":
        codec.bind(codec.validate(scenario(NORMAL)), protocols.validate(p), ChannelKind.SERIAL)
    else:
        with pytest.raises(FormatError):
            codec.bind(codec.validate(scenario(NORMAL)), protocols.validate(p), ChannelKind.SERIAL)


def test_no_response_requires_explicit_silence_or_garbage() -> None:
    p = protocol()
    del p["commands"][0]["response"]
    doc = protocols.validate(p)
    with pytest.raises(FormatError):
        codec.bind(codec.validate(scenario(NORMAL)), doc, ChannelKind.SERIAL)
    codec.bind(codec.validate(scenario({"fault": "silence"})), doc, ChannelKind.SERIAL)


def test_empty_request_is_not_a_stream_pattern() -> None:
    p = protocol()
    p["defaults"]["layout"]["blocks"] = []
    with pytest.raises(FormatError, match="frame.error.size"):
        codec.bind(codec.validate(scenario(NORMAL)), protocols.validate(p), ChannelKind.SERIAL)


def test_address_literal_uses_the_resolved_session_field_type() -> None:
    p = protocol()
    p["defaults"]["layout"]["blocks"].insert(
        0, {"id": "target", "kind": "address", "source": "session", "type": "bytes", "size": 2}
    )
    doc = codec.validate(scenario(NORMAL | {"address": "AB CD"}))
    device = codec.bind(doc, protocols.validate(p), ChannelKind.SERIAL).device
    device.consume(b"\xab\xcd" + REQUEST, 0)
    assert device.produce(10, 0) == Chunk(REPLY)
    with pytest.raises(FormatError):
        codec.bind(doc, protocols.validate(protocol()), ChannelKind.SERIAL)


def test_corruption_is_applied_before_stuffing() -> None:
    p = protocol()
    p["defaults"]["escaping"] = {"enabled": True, "preset": "slip"}
    doc = codec.validate(scenario({"fault": "wrong_checksum", "values": {"reading": 0x90}}))
    device = codec.bind(doc, protocols.validate(p), ChannelKind.SERIAL).device
    device.consume(REQUEST, 0)
    assert device.produce(10, 0) == Chunk(b"Q\0\x90\xdb\xdc\r")


def test_garbage_is_subject_to_the_same_frame_limit() -> None:
    with pytest.raises(FormatError, match="formats.limit"):
        codec.validate(scenario({"fault": "garbage", "garbage": "FF " * 65536 + "00"}))


def test_stream_fallback_keeps_an_overlapping_prefix() -> None:
    p = protocol()
    p["commands"][0]["code"] = "41 41 42"
    doc = codec.validate(scenario({"fault": "garbage", "garbage": "00"}))
    device = codec.bind(doc, protocols.validate(p), ChannelKind.TCP_CLIENT).device
    device.consume_stream(b"AAAAB\x01", 0)
    assert device.produce(5, 0) == Chunk(b"\x00")


def test_silence_cannot_have_a_delivery_delay() -> None:
    with pytest.raises(FormatError):
        codec.validate(scenario({"fault": "silence", "delay_ms": 1}))


@pytest.mark.parametrize("first_read_ns", [0, 4_999_999, 5_000_000])
def test_reset_starts_state_age_at_reset_on_a_running_clock(first_read_ns: int) -> None:
    warm = Chunk(b"Q\x00+z\r")
    sim = simulate(NORMAL, {"after_ms": 5, "values": {"reading": 43}})
    clock = Scheduler()
    link = sim.loopback(clock)
    clock.advance_to(8_000_000)
    link.open()
    clock.advance_to(13_000_000)
    link.write(REQUEST, 1)
    assert link.read(10, 0) == warm
    clock.at(17_000_000, sim.device.reset)
    clock.advance_to(17_000_000 + first_read_ns)
    link.write(REQUEST, 1)
    assert link.read(10, 0) == (warm if first_read_ns == 5_000_000 else Chunk(REPLY))
    link.close()
    clock.advance_to(22_000_000)
    link.open()
    link.write(REQUEST, 1)
    assert link.read(10, 0) == warm
    assert clock.monotonic_ns() == 22_000_000


@pytest.mark.parametrize("direction", ["request", "response"])
def test_udp_wire_limit_depends_on_channel(direction: str) -> None:
    for size in (65507, 65508):
        p = protocol()
        if direction == "request":
            p["defaults"]["layout"]["blocks"].append(
                {"id": "pad", "kind": "const", "bytes": bytes(size - len(REQUEST)).hex(" ")}
            )
            request = REQUEST + bytes(size - len(REQUEST))
            expected = REPLY
        else:
            p["commands"][0]["response"]["layout"]["blocks"][1].update(type="bytes", size=size - 3)
            request = REQUEST
            expected = b"Q" + bytes(size - 3) + b"Q\r"
        rule = (
            NORMAL if direction == "request" else {"values": {"reading": bytes(size - 3).hex(" ")}}
        )
        doc = codec.validate(scenario(rule))
        snapshot = protocols.validate(p)
        if size == 65508:
            with pytest.raises(FormatError, match="formats.limit"):
                codec.bind(doc, snapshot, ChannelKind.UDP)
            channel = ChannelKind.TCP_CLIENT
        else:
            channel = ChannelKind.UDP
        device = codec.bind(doc, snapshot, channel).device
        device.consume(request, 0)
        assert device.produce(size, 0) == Chunk(expected)


@pytest.mark.parametrize(
    ("values", "expected"),
    [({}, b"Q"), ({"reading": 42}, b"Q\0*"), ({"reading": 42, "extra": 1}, b"Q\0*\1")],
)
def test_unassigned_optional_suffix_matches_original_plan(values: Tree, expected: bytes) -> None:
    p = protocol()
    blocks = p["commands"][0]["response"]["layout"]["blocks"]
    blocks[1]["optional"] = True
    blocks[2:] = [{"id": "extra", "kind": "field", "type": "u8", "optional": True}]
    doc = protocols.validate(p)
    device = codec.bind(
        codec.validate(scenario({"values": values})), doc, ChannelKind.SERIAL
    ).device
    device.consume(REQUEST, 0)
    assert device.produce(10, 0) == Chunk(expected)
    plan = ReceivePlan.for_command(resolve(doc.protocol, "read"), message=True)
    (frame,) = Deframer(plan).feed(expected, 0)
    assert frame.matches
    for invalid in ({"extra": 1}, {"reading": -1}):
        with pytest.raises(FormatError):
            codec.bind(codec.validate(scenario({"values": invalid})), doc, ChannelKind.SERIAL)


@pytest.mark.parametrize(
    ("source", "key", "value"),
    [
        ("values_expr", "reading", "1 / 0"),
        ("values_expr", "missing", "1"),
        ("values", "reading", -1),
        ("values", "missing", 42),
    ],
)
def test_binding_errors_identify_the_assignment(source: str, key: str, value: object) -> None:
    with pytest.raises(FormatError) as error:
        simulate({source: {key: value}})
    assert error.value.problem.path == f"rules[r0].{source}.{key}"


@pytest.mark.parametrize(
    ("rule", "field"),
    [
        ({"fault": "silence", "values_expr": {"reading": "0"}}, "values_expr.reading"),
        (NORMAL | {"values_expr": {"reading": "0"}}, "values_expr.reading"),
    ],
)
def test_conflicting_assignments_name_their_actual_source(rule: Tree, field: str) -> None:
    with pytest.raises(FormatError) as error:
        codec.validate(scenario(rule))
    assert error.value.problem.path == f"rules[r0].{field}"


def test_omission_preserves_ranges_and_cannot_remove_partial_bits() -> None:
    p = protocol()
    blocks = p["commands"][0]["response"]["layout"]["blocks"]
    blocks[1:] = [
        {
            "id": "extra",
            "kind": "bits",
            "size": 1,
            "optional": True,
            "fields": [
                {"id": "a", "offset": 0, "width": 1},
                {"id": "b", "offset": 1, "width": 7},
            ],
        }
    ]
    doc = protocols.validate(p)
    device = codec.bind(codec.validate(scenario({})), doc, ChannelKind.SERIAL).device
    device.consume(REQUEST, 0)
    assert device.produce(10, 0) == Chunk(b"Q")
    with pytest.raises(FormatError):
        codec.bind(codec.validate(scenario({"values": {"a": 1}})), doc, ChannelKind.SERIAL)

    blocks.insert(
        1, {"id": "len", "kind": "length", "size": 1, "range": {"from": "cmd", "to": "extra"}}
    )
    doc = protocols.validate(p)
    with pytest.raises(FormatError):
        codec.bind(codec.validate(scenario({})), doc, ChannelKind.SERIAL)


@pytest.mark.parametrize("expr", ["1 / 0", "blk.missing[0]", "blk.check[0]", "blk.reading[0]"])
def test_bit_assignment_diagnostic_names_the_component(expr: str) -> None:
    p = protocol()
    p["commands"][0]["response"]["layout"]["blocks"][1] = {
        "id": "reading",
        "kind": "bits",
        "size": 1,
        "fields": [{"id": "v", "offset": 0, "width": 8}],
    }
    doc = codec.validate(scenario({"values_expr": {"v": expr}}))
    with pytest.raises(FormatError) as error:
        codec.bind(doc, protocols.validate(p), ChannelKind.SERIAL)
    assert error.value.problem.path == "rules[r0].values_expr.v"


@pytest.mark.parametrize("extra_literal", [False, True])
def test_indirect_expression_cycle_identifies_the_rule(extra_literal: bool) -> None:
    p = protocol()
    blocks = p["commands"][0]["response"]["layout"]["blocks"]
    blocks[1:] = [{"id": key, "kind": "field", "type": "u8"} for key in ("left", "right")]
    rule: Tree = {"values_expr": {"left": "blk.right[0]", "right": "blk.left[0]"}}
    if extra_literal:
        blocks.append({"id": "layout", "kind": "field", "type": "u8"})
        rule["values"] = {"layout": 9}
    doc = protocols.validate(p)
    with pytest.raises(FormatError) as error:
        codec.bind(codec.validate(scenario(rule)), doc, ChannelKind.SERIAL)
    assert error.value.problem.code == "frame.error.dependency"
    assert error.value.problem.path == "rules[r0]"

    rule["values_expr"]["right"] = "5"
    device = codec.bind(codec.validate(scenario(rule)), doc, ChannelKind.SERIAL).device
    device.consume(REQUEST, 0)
    assert device.produce(8, 0) == Chunk(b"Q\x05\x05" + (b"\x09" if extra_literal else b""))


def test_virtual_reset_discards_the_unread_tail_without_rewinding_time() -> None:
    sim = simulate(NORMAL, link={"chunk_size": 2, "gap_ms": 1})
    clock = Scheduler()
    link = sim.loopback(clock)
    link.open()
    link.write(REQUEST, 1)
    assert link.read(10, 0) == Chunk(REPLY[:2], False)
    sim.device.reset()
    assert link.read(10, 0.002) is None
    assert clock.monotonic_ns() == 2_000_000
    link.write(REQUEST, 1)
    assert link.read(10, 0) == Chunk(REPLY[:2], False)
    assert link.read(10, 0.001) == Chunk(REPLY[2:4], False)
    assert link.read(10, 0.001) == Chunk(REPLY[4:])
    link.close()


def test_direct_cycle_on_field_named_layout_still_identifies_the_field() -> None:
    p = protocol()
    blocks = p["commands"][0]["response"]["layout"]["blocks"]
    blocks[1:] = [{"id": "layout", "kind": "field", "type": "u8"}]
    rule = {"values_expr": {"layout": "blk.layout[0]"}}
    with pytest.raises(FormatError) as error:
        codec.bind(codec.validate(scenario(rule)), protocols.validate(p), ChannelKind.SERIAL)
    assert error.value.problem.path == "rules[r0].values_expr.layout"


@pytest.mark.parametrize(
    ("field", "invalid", "valid", "wire"),
    [
        ({"type": "u8"}, 256, 42, b"*"),
        ({"type": "bytes", "size": 2}, "AB", "AB CD", b"\xab\xcd"),
        ({"type": "bytes", "size": 2}, "ZZ", "AB CD", b"\xab\xcd"),
    ],
)
def test_session_address_error_identifies_the_address(
    field: Tree, invalid: object, valid: object, wire: bytes
) -> None:
    p = protocol()
    p["defaults"]["layout"]["blocks"].append(
        {"id": "target", "kind": "address", "source": "session", **field}
    )
    doc = protocols.validate(p)
    with pytest.raises(FormatError) as error:
        codec.bind(codec.validate(scenario(NORMAL | {"address": invalid})), doc, ChannelKind.UDP)
    assert error.value.problem.path == "rules[r0].address"
    device = codec.bind(
        codec.validate(scenario(NORMAL | {"address": valid})), doc, ChannelKind.UDP
    ).device
    device.consume(REQUEST + wire, 0)
    assert device.produce(10, 0) == Chunk(REPLY)


@pytest.mark.parametrize(
    ("address", "number", "source"),
    [(256, 1, "address"), (42, 256, "params.n"), (256, 256, "params.n")],
)
def test_request_diagnostic_distinguishes_identical_block_and_parameter_ids(
    address: int, number: int, source: str
) -> None:
    p = protocol()
    p["defaults"]["layout"]["blocks"].append(
        {"id": "n", "kind": "address", "type": "u8", "source": "session"}
    )
    rule = NORMAL | {"address": address, "params": {"n": number}}
    doc = protocols.validate(p)
    with pytest.raises(FormatError) as error:
        codec.bind(codec.validate(scenario(rule)), doc, ChannelKind.SERIAL)
    assert error.value.problem.path == "rules[r0]." + source


def test_request_diagnostic_uses_the_parameter_source_of_a_narrower_field() -> None:
    p = protocol()
    p["commands"][0]["params"][0]["type"] = "u16"
    doc = protocols.validate(p)
    rule = NORMAL | {"params": {"n": 256}}
    with pytest.raises(FormatError) as error:
        codec.bind(codec.validate(scenario(rule)), doc, ChannelKind.SERIAL)
    assert error.value.problem.path == "rules[r0].params.n"


def test_request_diagnostic_does_not_blame_a_parameter_for_a_constant_expression() -> None:
    p = protocol()
    p["defaults"]["layout"]["blocks"].append(
        {"id": "n", "kind": "field", "type": "u8", "expr": "256"}
    )
    doc = protocols.validate(p)
    with pytest.raises(FormatError) as error:
        codec.bind(codec.validate(scenario(NORMAL | {"params": {"n": 1}})), doc, ChannelKind.SERIAL)
    assert error.value.problem.path == "rules[r0]"


def test_response_diagnostic_identifies_session_address() -> None:
    p = protocol()
    p["commands"][0]["response"]["layout"]["blocks"].append(
        {"id": "target", "kind": "address", "type": "u8", "source": "session"}
    )
    doc = protocols.validate(p)
    with pytest.raises(FormatError) as error:
        codec.bind(codec.validate(scenario(NORMAL | {"address": 256})), doc, ChannelKind.SERIAL)
    assert error.value.problem.path == "rules[r0].address"


def test_missing_parameter_does_not_blame_an_address_with_the_same_id() -> None:
    p = protocol()
    del p["commands"][0]["params"][0]["default"]
    p["defaults"]["layout"]["blocks"].append(
        {"id": "n", "kind": "address", "type": "u8", "source": "session"}
    )
    doc = protocols.validate(p)
    with pytest.raises(FormatError) as error:
        codec.bind(codec.validate(scenario(NORMAL | {"address": 42})), doc, ChannelKind.SERIAL)
    assert error.value.problem.code == "frame.error.parameter"
    assert error.value.problem.path == "rules[r0]"


@pytest.mark.parametrize("address_first", [False, True])
def test_scoped_component_and_address_id_collision_uses_rule(address_first: bool) -> None:
    p = protocol()
    flags = {
        "id": "flags",
        "kind": "bits",
        "size": 1,
        "fields": [{"id": "target", "param": "n", "offset": 0, "width": 1}],
    }
    address = {"id": "target", "kind": "address", "source": "session", "type": "u8"}
    blocks = p["defaults"]["layout"]["blocks"]
    blocks.extend([address, flags] if address_first else [flags, address])
    doc = protocols.validate(p)
    for target, n in ((256, 1), (42, 2)):
        rule = NORMAL | {"address": target, "params": {"n": n}}
        with pytest.raises(FormatError) as error:
            codec.bind(codec.validate(scenario(rule)), doc, ChannelKind.UDP)
        assert error.value.problem.path == "rules[r0]"

    valid = NORMAL | {"address": 42, "params": {"n": 1}}
    device = codec.bind(codec.validate(scenario(valid)), doc, ChannelKind.UDP).device
    device.consume(REQUEST + (b"*\x01" if address_first else b"\x01*"), 0)
    assert device.produce(10, 0) == Chunk(REPLY)


def test_bit_block_and_its_component_can_share_an_id() -> None:
    p = protocol()
    p["defaults"]["layout"]["blocks"].append(
        {
            "id": "flags",
            "kind": "bits",
            "size": 1,
            "fields": [{"id": "flags", "param": "n", "offset": 0, "width": 1}],
        }
    )
    doc = protocols.validate(p)
    with pytest.raises(FormatError) as error:
        codec.bind(codec.validate(scenario(NORMAL | {"params": {"n": 2}})), doc, ChannelKind.UDP)
    assert error.value.problem.path == "rules[r0]"
    device = codec.bind(codec.validate(scenario(NORMAL)), doc, ChannelKind.UDP).device
    device.consume(REQUEST + b"\x01", 0)
    assert device.produce(10, 0) == Chunk(REPLY)
