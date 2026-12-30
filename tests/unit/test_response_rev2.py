"""Second review-fix round regressions (N1-N6): budgets, pairing, side-table and scope."""

from dataclasses import replace
import subprocess
import sys
import time
from time import thread_time
from typing import Any, cast

import pytest

from protobench import lazy
import unittest.mock

from protobench.application.exchange import Exchange
from protobench.domain.devices import ChannelKind
from protobench.domain.model.layout import BitField, Bits, Block, Const, Field, Repeat
from protobench.domain.model.protocol import Match, Parameter, Receive, Settings
from protobench.domain.model.types import Invalid
from protobench.domain.receive import BlockValue, Received, ResponsePlan
from protobench_frames.receive.response import _field_names
from protobench.domain.transport import Frame, Rx, StateChanged, ChannelState
from protobench.infrastructure.formats import Codec, FormatError
from protobench.infrastructure.formats.device import DeviceCodec

_UNIT_SETTINGS = Settings(receive=Receive("none"))


def _plan(alts: tuple[tuple[Block, ...], ...], when: tuple[str, ...]) -> ResponsePlan:
    return ResponsePlan(
        settings=_UNIT_SETTINGS, alternatives=alts, variant_when=when, match=Match("next")
    )


def _bv(value: int = 1) -> BlockValue:
    return BlockValue("v", "v", "field", 0, 1, value, bytes([value & 0xFF]), field=True)


def test_n1_static_false_variants_skip_field_decode_under_global_budget() -> None:
    inner = tuple(Field(f"f{k}", "u8") for k in range(4))
    layout = (Repeat("r", "4000", inner), Field("tail", "bytes", size="rest"))
    plan = _plan(tuple([layout] * 256), ("False",) * 256)
    t0, c0 = time.monotonic(), thread_time()
    with pytest.raises(Invalid) as exc:
        plan.decode(b"\x01" * 16001)
    wall_ms = (time.monotonic() - t0) * 1000
    cpu_ms = (thread_time() - c0) * 1000
    assert exc.value.problem.code == "receive.error.variant"
    assert wall_ms < 100 and cpu_ms < 100


def _node_limit_plan() -> ResponsePlan:
    inner = tuple(Field(f"f{k}", "u8") for k in range(4))
    layout = (Repeat("r", "4000", inner), Const("tail", b"\xff" * 8))
    return _plan((layout,) * 256, ("True",) * 256)


def test_n1_one_shared_global_node_ceiling_stops_instead_of_iterating_256() -> None:
    plan = _node_limit_plan()
    calls: list[int] = []
    orig = ResponsePlan._decode_one

    def wrapped(self: ResponsePlan, *args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        return orig(self, *args, **kwargs)

    with unittest.mock.patch.object(ResponsePlan, "_decode_one", wrapped):
        with pytest.raises(Invalid) as exc:
            plan.decode(_NODE_LIMIT_DATA)
    assert exc.value.problem.code == "receive.error.limit"
    assert len(calls) == 2


def _early_value_plan() -> ResponsePlan:
    inner = tuple(Field(f"f{k}", "u8") for k in range(2))
    bad_val = (Field("tag", "u8", value=2), Repeat("r", "3000", inner))
    good = (Field("tag", "u8", value=1), Repeat("r", "3000", inner), Field("ok", "u8"))
    return _plan((bad_val, bad_val, good), ("True", "True", "True"))


_EARLY_DATA = b"\x01" + b"\x05" * 6000 + b"\x2a"
_NODE_LIMIT_DATA = b"\x01" * (65536 - 64)


def test_n1_decode_time_budgets() -> None:
    """Keep coverage and objects from earlier tests out of the wall-clock probe."""
    subprocess.run([sys.executable, __file__], check=True, timeout=30)


def _measure_decode_budgets() -> None:
    plan = _node_limit_plan()
    start = time.perf_counter()
    with pytest.raises(Invalid) as error:
        plan.decode(_NODE_LIMIT_DATA)
    elapsed_ms = (time.perf_counter() - start) * 1000
    assert error.value.problem.code == "receive.error.limit"
    assert elapsed_ms < 1000, elapsed_ms

    plan = _early_value_plan()
    start = time.perf_counter()
    res = plan.decode(_EARLY_DATA)
    elapsed_ms = (time.perf_counter() - start) * 1000
    assert [v.value for v in res.values if v.id == "ok"] == [42]
    assert elapsed_ms < 500, elapsed_ms


def test_n1_early_value_and_dynamic_when_abort_before_expensive_repeat() -> None:
    res = _early_value_plan().decode(_EARLY_DATA)
    assert [v.value for v in res.values if v.id == "ok"] == [42]

    inner = tuple(Field(f"f{k}", "u8") for k in range(2))
    # Dynamic `when` on leading field must abort before the 3000-item Repeat.
    dyn_bad = (Field("mode", "u8"), Repeat("r", "3000", inner), Const("t", b"\xff"))
    dyn_good = (Field("mode", "u8"), Repeat("r", "10", inner), Field("ok", "u8"))
    dyn = _plan((dyn_bad, dyn_good), ("mode == 2", "mode == 1"))
    res2 = dyn.decode(b"\x01" + b"\x07" * 20 + b"\x2a")
    assert any(v.id == "ok" for v in res2.values)


def test_n1_when_depending_on_trailing_field_checked_after_dependency() -> None:
    lay1 = (Field("mode", "u8"), Field("flag", "u8"))
    lay2 = (Field("mode", "u8"), Field("flag", "u8"), Field("extra", "u8"))
    plan = _plan((lay1, lay2), ("flag == 2", "flag == 3"))
    assert plan.decode(b"\x01\x02").values[-1].value == 2
    r = plan.decode(b"\x01\x03\x09")
    assert r.values[-1].value == 9


def test_n2_trim_evicts_side_table_by_seq_without_scanning_dict() -> None:
    class NoScanDict(dict[int, Any]):
        def items(self) -> Any:  # pragma: no cover - tripwire
            raise AssertionError("side-table scan")

        def keys(self) -> Any:  # pragma: no cover - tripwire
            raise AssertionError("side-table scan")

        def __iter__(self) -> Any:  # pragma: no cover - tripwire
            raise AssertionError("side-table scan")

    ex = Exchange("s", limit=2000, budget=64 * 1024 * 1024)
    ex._decoded = NoScanDict()
    t0 = time.monotonic()
    for i in range(20000):
        w = b"\x99" + bytes([i % 256])
        ex.post(Rx(i * 10, w, peer="P", chunk_id=i + 1))
        ex.post(
            Frame(
                i * 10 + 1,
                w,
                None,
                "P",
                Received(
                    w,
                    w,
                    i * 10,
                    values=(_bv(i % 256),),
                    command_id="u",
                    unsolicited=True,
                    decoded_response=True,
                ),
                chunk_id=i + 1,
            )
        )
    elapsed = time.monotonic() - t0
    assert len(ex._decoded) <= 2000
    first = ex._ring[0].seq
    assert first >= 1 and all(ex._decoded.get(r.seq) is not None for r in list(ex._ring))
    assert elapsed < 3.0
    ex.resize(10)
    assert len(ex._decoded) <= 10


def test_n2_eviction_pops_exact_decoded_keys() -> None:
    ex = Exchange("s", limit=5, budget=10_000_000)
    for i in range(20):
        w = b"\x99\x01"
        ex.post(Rx(i, w, chunk_id=i + 1))
        ex.post(
            Frame(
                i,
                w,
                None,
                "",
                Received(w, w, i, values=(_bv(),), command_id="c", decoded_response=True),
                chunk_id=i + 1,
            )
        )
    assert len(ex._decoded) <= 5 and len(ex._ring) <= 5
    for key in list(ex._decoded.keys()):
        assert key >= ex._ring[0].seq


def test_n3_substring_containment_never_pairs_unrelated_frame() -> None:
    ex = Exchange("s")
    ex.post(Rx(10, b"\xaa\x01\x02\xbb", peer="P"))
    ex.post(
        Frame(
            20,
            b"\x01",
            9,
            "P",
            Received(
                b"\x01",
                b"\x01",
                20,
                matches=True,
                command_id="OTHER",
                values=(_bv(1),),
                decoded_response=True,
            ),
        )
    )
    rows = ex.since(0).records
    chunk_row = next(r for r in rows if r.raw == b"\xaa\x01\x02\xbb")
    assert chunk_row.command_id is None and chunk_row.decoded == ()
    assert not chunk_row.unsolicited and chunk_row.tx_ref is None


def test_n3_exact_chunk_id_multi_frame_keeps_both_decodes_and_single_row() -> None:
    ex = Exchange("s")
    chunk_wire = b"\xaa\xbb\x99\x01\x99\x02"
    ex.post(Rx(10, chunk_wire, peer="P", chunk_id=77))
    for i, m in enumerate((1, 2)):
        w = bytes([0x99, m])
        vals = (BlockValue("m", "m", "field", 1, 2, m, bytes([m]), field=True),)
        ex.post(
            Frame(
                11 + i,
                w,
                None,
                "P",
                Received(
                    w,
                    w,
                    11 + i,
                    values=vals,
                    command_id="u1",
                    unsolicited=True,
                    decoded_response=True,
                ),
                chunk_id=77,
            )
        )
    rx_rows = [r for r in ex.since(0).records if r.direction == "rx"]
    assert len(rx_rows) == 1 and ex.stats.rx_frames == 1
    assert len(rx_rows[0].frames) == 2
    assert [v.value for f in rx_rows[0].frames for v in f.decoded if v.id == "m"] == [1, 2]
    assert [v.value for v in rx_rows[0].decoded if v.id == "m"] == [1, 2]
    assert len(ex._rx_pending) == 0


def test_n3_repeated_identical_frames_and_legacy_exact_pairing_consume_once() -> None:
    ex = Exchange("s")
    ex.post(Rx(10, b"\x01", peer="P", chunk_id=1))
    ex.post(Rx(11, b"\x01", peer="P", chunk_id=2))
    ex.post(
        Frame(
            12,
            b"\x01",
            None,
            "P",
            Received(b"\x01", b"\x01", 12, values=(_bv(2),), decoded_response=True),
            chunk_id=2,
        )
    )
    ex.post(
        Frame(
            13,
            b"\x01",
            None,
            "P",
            Received(b"\x01", b"\x01", 13, values=(_bv(1),), decoded_response=True),
            chunk_id=1,
        )
    )
    rows = [r for r in ex.since(0).records if r.direction == "rx"]
    assert len(rows) == 2
    assert [rows[0].decoded[0].value, rows[1].decoded[0].value] == [1, 2]

    leg = Exchange("legacy")
    leg.post(Rx(1, b"\x01"))
    leg.post(Rx(2, b"\x01"))
    leg.post(
        Frame(
            3,
            b"\x01",
            None,
            "",
            Received(b"\x01", b"\x01", 3, values=(_bv(9),), decoded_response=True),
        )
    )
    leg_rows = [r for r in leg.since(0).records if r.direction == "rx"]
    assert leg_rows[0].decoded[0].value == 9 and leg_rows[1].decoded == ()
    assert len(leg._rx_pending) == 1


def test_n3_pairing_state_cleared_on_reconnect_and_clear() -> None:
    ex = Exchange("s")
    ex.post(Rx(1, b"\x01", chunk_id=10))
    ex.post(Rx(2, b"\x02"))
    assert ex._rx_pending and ex._chunk_seqs
    ex.post(StateChanged(ChannelState.RECONNECTING))
    assert not ex._rx_pending and not ex._chunk_seqs
    ex.post(Rx(3, b"\x03", chunk_id=11))
    ex.clear()
    assert not ex._rx_pending and not ex._chunk_seqs and not ex._decoded


def test_n4_bits_component_collisions_rejected_at_compile_and_import() -> None:
    cases: list[tuple[Block, ...]] = [
        (Bits("b1", 1, (BitField("mode", 0, 2),)), Bits("b2", 1, (BitField("mode", 0, 2),))),
        (Field("mode", "u8"), Bits("b", 1, (BitField("mode", 0, 2),))),
        (Bits("b", 1, (BitField("m", 0, 2), BitField("m", 2, 2))),),
        (Repeat("r", "1", (Field("x", "u8"), Bits("bb", 1, (BitField("x", 0, 2),)))),),
    ]
    for blocks in cases:
        with pytest.raises(Invalid) as exc:
            ResponsePlan(settings=_UNIT_SETTINGS, blocks=blocks, match=Match("next"))
        assert exc.value.problem.code == "frame.error.identity"

    ok_blocks = (
        Bits("b1", 1, (BitField("m1", 0, 2),)),
        Bits("b2", 1, (BitField("m2", 0, 2),)),
        Field("top", "u8"),
    )
    ok_plan = ResponsePlan(settings=_UNIT_SETTINGS, blocks=ok_blocks, match=Match("next"))
    published = [b.id for b in ok_blocks if isinstance(b, Field)] + [
        f.id for b in ok_blocks if isinstance(b, Bits) for f in b.fields
    ]
    assert len(_field_names(ok_blocks)) == len(published)
    assert len(ok_plan.decode(b"\x01\x02\x03").values) > 0

    tree = {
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
                "response": {
                    "match": {"mode": "next"},
                    "layout": {
                        "blocks": [
                            {
                                "id": "b1",
                                "kind": "bits",
                                "size": 1,
                                "fields": [{"id": "mode", "offset": 0, "width": 2}],
                            },
                            {
                                "id": "b2",
                                "kind": "bits",
                                "size": 1,
                                "fields": [{"id": "mode", "offset": 0, "width": 2}],
                            },
                        ]
                    },
                },
            }
        ],
    }
    with pytest.raises(FormatError) as fmt_exc:
        Codec(lazy.load).validate(tree)
    assert fmt_exc.value.problem.code == "frame.error.identity"


def _deep_repeat(depth: int) -> Block:
    blk: Block = Field("v", "u8")
    for i in range(depth):
        blk = Repeat(f"r{i}", "1", (blk,))
    return blk


def _bind_with_response(blocks: Any) -> Any:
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
                "response": {
                    "match": {"mode": "next"},
                    "layout": {"blocks": [{"id": "v", "kind": "field", "type": "u8"}]},
                },
            }
        ],
    }
    dt = {
        "format": "protobench.device",
        "format_version": 1,
        "app": {"version": "1.0.0.0"},
        "protocol": "p",
        "rules": [{"id": "r0", "command": "A", "values": {}}],
    }
    protocols, devices = Codec(lazy.load), DeviceCodec(lazy.load)
    pdoc = protocols.validate(pt)
    ddoc = devices.validate(dt)
    cmd = replace(pdoc.protocol.commands[0], response=blocks)
    proto = replace(pdoc.protocol, commands=(cmd,))
    return devices.bind(replace(pdoc, _projection=proto), ddoc, ChannelKind.SERIAL)


def test_n6_deep_and_cyclic_repeat_typed_errors_never_recursion_error() -> None:
    import sys

    deep = (_deep_repeat(2000),)
    old_limit = sys.getrecursionlimit()
    sys.setrecursionlimit(600)
    try:
        with pytest.raises(Invalid) as exc:
            ResponsePlan(settings=_UNIT_SETTINGS, blocks=deep, match=Match("next"))
        assert exc.value.problem.code == "receive.error.repeat"
        with pytest.raises(FormatError):
            _bind_with_response(deep)
    finally:
        sys.setrecursionlimit(old_limit)

    items: list[Block] = [Field("v", "u8")]
    loop_repeat = Repeat("loop", "1", cast(Any, items))
    items.append(loop_repeat)
    cyclic = (loop_repeat,)
    with pytest.raises(Invalid) as cyc_exc:
        ResponsePlan(settings=_UNIT_SETTINGS, blocks=cyclic, match=Match("next"))
    assert cyc_exc.value.problem.code in (
        "receive.error.repeat",
        "frame.error.value",
        "frame.error.identity",
    )
    with pytest.raises(FormatError):
        _bind_with_response(cyclic)

    ok9 = _deep_repeat(8)
    ResponsePlan(settings=_UNIT_SETTINGS, blocks=(ok9,), match=Match("next"))


def test_new1_decoded_side_table_counts_toward_byte_budget_and_eviction() -> None:
    from protobench.application.exchange import MIB

    budget = 2 * MIB
    ex = Exchange("s", limit=200_000, budget=budget)
    posted = 1500
    for i in range(posted):
        w = b"\x99\x01\x02\x03"
        ex.post(Rx(i * 100, w, peer="P", chunk_id=i + 1))
        for f in range(6):
            vals = tuple(
                BlockValue(
                    f"f{j}", f"f{j}", "field", 0, 1, i + j, b"\x00" * 2, field=True, unit="V"
                )
                for j in range(8)
            )
            ex.post(
                Frame(
                    i * 100 + 1 + f,
                    w,
                    None,
                    "P",
                    Received(
                        w,
                        w,
                        i * 100,
                        values=vals,
                        command_id="u",
                        unsolicited=True,
                        decoded_response=True,
                    ),
                    chunk_id=i + 1,
                )
            )
    live_seqs = {r.seq for r in ex._ring}
    assert 0 < len(ex._ring) < posted
    assert 0 < ex._bytes <= budget
    assert set(ex._decoded) == live_seqs
    assert ex._bytes > sum(r.memory_cost for r in ex._ring)
    ex.resize(10)
    assert len(ex._ring) <= 10 and ex._bytes <= budget
    assert set(ex._decoded) <= {r.seq for r in ex._ring}
    ex.post(Rx(10_000_000, b"\xff" * (3 * MIB)))
    assert not ex._ring and not ex._decoded and not ex._decoded_cost and ex._bytes == 0
    ex.clear()
    assert ex._bytes == 0 and not ex._decoded and not ex._ring


def test_new2_static_when_does_not_swallow_nonbool_or_error_or_calls() -> None:
    lay1 = (Field("x", "u8"),)
    lay2 = (Field("z", "u8"),)
    non_bool = _plan((lay1, lay2), ("1 + 2", "True"))
    assert non_bool._static_when == (None, True)
    with pytest.raises(Invalid) as nb_exc:
        non_bool.decode(b"\x05")
    assert nb_exc.value.problem.code == "receive.error.expression"

    div_zero = _plan((lay1, lay2), ("1 / 0 > 0", "True"))
    assert div_zero._static_when == (None, True)
    with pytest.raises(Invalid) as dz_exc:
        div_zero.decode(b"\x05")
    assert dz_exc.value.problem.code == "expr.error.division_by_zero"

    dyn_non_bool = _plan((lay1, lay2), ("x + 1", "True"))
    with pytest.raises(Invalid) as dnb_exc:
        dyn_non_bool.decode(b"\x05")
    assert dnb_exc.value.problem.code == "receive.error.expression"

    clock_plan = _plan((lay1, lay2), ("now_ms() == 1", "True"))
    assert clock_plan._static_when == (None, True)
    assert [v.id for v in clock_plan.decode(b"\x07").values if v.field] == ["z"]

    counter_plan = _plan((lay1, lay2), ("counter() == 0", "True"))
    assert counter_plan._static_when[0] is None

    const_false = _plan((lay1, lay2), ("False", "True"))
    assert const_false._static_when == (False, True)

    p1 = ResponsePlan(
        settings=_UNIT_SETTINGS,
        alternatives=((Field("a", "u8"),), (Field("b", "u16"),)),
        variant_when=("p == 1", "p != 1"),
        parameters=(Parameter("p", "u8", default=None),),
        params={"p": 1},
        match=Match("next"),
    )
    p2 = replace(p1, params={"p": 2})
    assert p1._static_when == (True, False) and p2._static_when == (False, True)
    assert [v.id for v in p1.decode(b"\x01").values if v.field] == ["a"]
    assert [v.id for v in p2.decode(b"\x01\x00").values if v.field] == ["b"]


def test_new3_omitted_optional_when_dep_skips_candidate_not_all_variants() -> None:
    vo1 = (Field("a", "u8"), Field("opt", "u8", optional=True))
    vo2 = (Field("b", "u8"),)
    plan = _plan((vo1, vo2), ("opt == 1", "True"))
    omitted = plan.decode(b"\x05")
    assert [(v.id, v.value) for v in omitted.values if v.field] == [("b", 5)]

    present = plan.decode(b"\x05\x01")
    assert [(v.id, v.value) for v in present.values if v.field] == [("a", 5), ("opt", 1)]

    none_match = _plan((vo1, vo2), ("opt == 99", "False"))
    with pytest.raises(Invalid) as nm_exc:
        none_match.decode(b"\x05")
    assert nm_exc.value.problem.code == "receive.error.variant"

    short_first = _plan(((Field("w", "u16"),), (Field("z", "u8"),)), ("True", "True"))
    assert [v.id for v in short_first.decode(b"\x05").values if v.field] == ["z"]


if __name__ == "__main__":
    _measure_decode_budgets()
