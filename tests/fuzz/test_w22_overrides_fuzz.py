"""Fuzz scoped overrides, three-stage byte rules and computed field expressions."""

from __future__ import annotations

from hypothesis import example, given, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule, run_state_machine_as_test

from protobench.application.frame_blocks import set_byte_rule, context_for, remove_byte_rule
from protobench.application.protocol_editor import Draft, Row
from protobench.domain.formats.project import Projection
from protobench.domain.frame.builder import build
from protobench.domain.model.layout import Const, Field
from protobench.domain.model.protocol import Command, Overrides, Protocol
from protobench.domain.model.rules import ByteRule, InsertBytes, RemoveBytes, SetByte
from protobench.domain.resolve.resolver import resolve

STAGES = st.sampled_from(["logical", "framed", "wire", "escape", ""])

EXPRS = st.sampled_from(
    [
        "len(frame)",
        "blk.p[0] + 1",
        "u8(counter())",
        "now_ms() % 256",
        'crc("CRC-8", frame)',
        "__import__('os')",
        "x" * 1200,
        "(" * 40 + "1" + ")" * 40,
        "10 ** 60",
        "1 / 0",
        "frame[-99999]",
    ]
) | st.text(alphabet="0123456789abcxyz()+-*/[] .", max_size=80)

RULES = st.lists(
    st.one_of(
        st.integers(-40, 40).flatmap(
            lambda i: st.integers(0, 255).flatmap(
                lambda v: STAGES.map(lambda s: SetByte("r", i, value=v, stage=s))
            )
        ),
        st.integers(-40, 40).flatmap(
            lambda i: st.binary(min_size=0, max_size=5).flatmap(
                lambda b: STAGES.map(lambda s: InsertBytes("r", i, data=b, stage=s))
            )
        ),
        st.integers(-40, 40).flatmap(
            lambda i: st.integers(-2, 8).flatmap(
                lambda c: STAGES.map(lambda s: RemoveBytes("r", i, count=c, stage=s))
            )
        ),
    ),
    min_size=0,
    max_size=8,
)


@example(rules=(SetByte("r0", -1, value=0x16),), expr="counter()", trace=True)
@settings(max_examples=120, deadline=None)
@given(rules=RULES, expr=EXPRS, trace=st.booleans())
def test_override_and_computed_build_never_escape_typed_results(
    rules: tuple[ByteRule, ...], expr: str, trace: bool
) -> None:
    named = []
    for i, r in enumerate(rules):
        from dataclasses import replace

        named.append(replace(r, id=f"r{i}"))
    proto = Protocol(
        (Const("p", b"\x01\x02"), Field("f", "u8", expr=expr)),
        (Command("c"),),
    )
    send = Overrides(rules=tuple(named))
    resolved = resolve(proto, "c", send)
    result = build(resolved, trace=trace)
    plain = build(resolved, trace=False)
    assert result.wire == plain.wire
    assert bool(result.issues) == bool(plain.issues)
    if result.issues:
        assert result.wire == b""
    assert len(result.wire) <= 65536


class OverrideUndoMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        tree = {
            "format": "protobench.protocol",
            "format_version": 1,
            "app": {"version": "0.1.0.0"},
            "protocol": {"id": "sm", "name": "SM"},
            "defaults": {
                "layout": {
                    "blocks": [
                        {"id": "p", "kind": "const", "bytes": "02"},
                        {"id": "code", "kind": "code"},
                    ]
                }
            },
            "commands": [{"id": "c", "name": "C", "code": "01"}],
        }
        self.draft = Draft(tree)
        self.undo: list[Draft] = []
        self.redo: list[Draft] = []
        self.seq = 0

    def _commit(self, new_draft: Draft | None) -> None:
        if new_draft is not None and new_draft.tree() != self.draft.tree():
            self.undo.append(self.draft)
            self.draft = new_draft
            self.redo.clear()

    @rule(
        index=st.integers(-6, 6),
        value=st.integers(0, 255),
        stage=st.sampled_from(["logical", "framed", "wire"]),
    )
    def add_or_update_rule(self, index: int, value: int, stage: str) -> None:
        ctx = context_for(self.draft, Row("commands", "c"))
        self._commit(set_byte_rule(self.draft, ctx, index, value, stage=stage))

    @rule()
    def remove_one_rule(self) -> None:
        ctx = context_for(self.draft, Row("commands", "c"))
        tree = self.draft.tree()
        rules = tree["commands"][0].get("overrides", {}).get("rules", [])
        if rules:
            self._commit(remove_byte_rule(self.draft, ctx, rules[-1]["id"]))

    @rule()
    def undo_step(self) -> None:
        if self.undo:
            self.redo.append(self.draft)
            self.draft = self.undo.pop()

    @rule()
    def redo_step(self) -> None:
        if self.redo:
            self.undo.append(self.draft)
            self.draft = self.redo.pop()

    @invariant()
    def assert_model_consistent(self) -> None:
        proto = Projection().project(self.draft.tree())
        r = resolve(proto, "c")
        ids = [rule.id for rule in r.rules]
        assert len(ids) == len(set(ids))
        built = build(r)
        if built.issues:
            assert built.wire == b""


def test_override_undo_redo_state_machine() -> None:
    run_state_machine_as_test(OverrideUndoMachine, settings=None)
