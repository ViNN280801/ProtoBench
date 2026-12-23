"""Fuzz and stateful invariants for block layout operations, hex parser and undo."""

from __future__ import annotations

from typing import Any

import pytest
import shiboken6
from hypothesis import example, given, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule
from PySide6.QtWidgets import QApplication

from protobench import lazy
from protobench.application.edits import Document, EditCommand
from protobench.application.frame_blocks import (
    context_for,
    effective_slots,
    format_hex,
    hex_edit,
    insert_block,
    merge_blocks,
    move_block,
    parse_hex,
    reset_block,
    resize_block,
    set_byte_rule,
    split_block,
    visual_items,
)
from protobench.application.protocol_editor import Draft, Row
from protobench.domain.formats.project import Projection
from protobench.domain.frame.builder import build
from protobench.domain.model.types import Invalid
from protobench.domain.resolve.layout import valid_id
from protobench.domain.resolve.resolver import resolve
from protobench.infrastructure.protocol_editor import EditorFiles
from protobench.infrastructure.formats import Codec
from protobench.presentation.undo_qt import QtHistory
from protobench.presentation.viewmodels.frame_blocks import build_canvas_view

APP = QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def fuzz_files(tmp_path_factory: pytest.TempPathFactory) -> EditorFiles:
    return EditorFiles(lazy.load, "0.1.0.0", tmp_path_factory.mktemp("fb") / "lib")


def _base_tree() -> dict[str, Any]:
    return {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "protocol": {"id": "fuzz_blocks", "name": "Fuzz blocks"},
        "defaults": {
            "layout": {
                "blocks": [
                    {"id": "pre", "kind": "const", "bytes": "02"},
                    {"id": "code", "kind": "code"},
                    {"id": "f16", "kind": "field", "type": "u16", "value": 258},
                    {"id": "f8", "kind": "field", "type": "u8", "value": 3},
                    {"id": "body", "kind": "payload"},
                    {"id": "tail", "kind": "const", "bytes": "03 04"},
                ]
            }
        },
        "commands": [
            {
                "id": "c",
                "name": "C",
                "code": "10",
                "payload": [{"id": "pv", "kind": "field", "type": "u8", "value": 1}],
            }
        ],
    }


@pytest.mark.fuzz
@given(st.text(max_size=96))
def test_parse_hex_total_and_round_trip(text: str) -> None:
    try:
        data = parse_hex(text)
    except Invalid:
        return
    assert parse_hex(format_hex(data)) == data
    assert data.hex().upper().replace(" ", "") == format_hex(data).replace(" ", "")


@pytest.mark.fuzz
@example(payload=b"", after=0, extra=b"", rule_value=0)
@example(payload=b"\x00\x01\x02", after=0, extra=b"\xff", rule_value=91)
@example(payload=b"A", after=5, extra=b"", rule_value=255)
@given(
    payload=st.binary(min_size=0, max_size=32),
    after=st.integers(min_value=0, max_value=10),
    extra=st.binary(min_size=0, max_size=4),
    rule_value=st.integers(min_value=0, max_value=255),
)
def test_block_mutations_preserve_structure_and_preview(
    fuzz_files: EditorFiles,
    payload: bytes,
    after: int,
    extra: bytes,
    rule_value: int,
) -> None:
    files = fuzz_files
    draft = Draft(_base_tree())
    ctx = context_for(draft, Row("commands", "c"))
    original_tree = draft.tree()

    # Insert a raw block of random bytes, split it if long enough, then merge back.
    from protobench.application.frame_blocks import new_block

    blob = new_block("raw", "blob")
    blob["bytes"] = format_hex(payload if payload else b"\x00\x01")
    inserted, _ = insert_block(draft, ctx, "raw", after_key="tail", tree_block=blob)
    assert draft.tree() == original_tree  # input draft never mutated

    out = inserted
    if len(payload) >= 2:
        out = split_block(out, ctx, "blob", min(after + 1, len(payload) - 1))
        blocks_after_split = effective_slots(out.tree(), ctx).slots
        out = merge_blocks(out, ctx, "blob", "blob_2")
        ids_now = [b["id"] for b in effective_slots(out.tree(), ctx).slots]
        assert len(ids_now) == len(set(ids_now))
        assert len(blocks_after_split) == len(effective_slots(inserted.tree(), ctx).slots) + 1
        assert effective_slots(out.tree(), ctx).slots == effective_slots(inserted.tree(), ctx).slots

    resized = resize_block(out, ctx, "blob", max(0, min(8, len(extra))))
    assert resized is None or isinstance(resized, Draft)
    current = resized or out

    ruled = set_byte_rule(current, ctx, 0, rule_value, stage="wire")
    assert ruled is not None
    moved = move_block(ruled, ctx, "tail", "pre")
    current = moved or ruled

    # Patch op IDs unique and Layout applies our patches without identity/patch issues.
    slots_eff = effective_slots(current.tree(), ctx)
    proto = Projection().project(_known(current.tree()))
    resolved = resolve(proto, "c")
    assert resolved.issues == (), resolved.issues

    checked = files.check(current, "c", None)
    assert checked.frame.issues == (), checked.frame.issues
    view = build_canvas_view(current.tree(), ctx, checked, 3)
    assert view.concatenated_wire() == checked.frame.wire
    assert view.hex_text == checked.frame.wire.hex(" ").upper()
    assert len([b["id"] for b in slots_eff.slots]) == len({b["id"] for b in slots_eff.slots})


def _known(tree: dict[str, Any]) -> dict[str, Any]:
    from protobench.domain.formats.descriptors import CHOICES, RECORDS

    fields = {m.name for name in CHOICES["Block"][1].values() for m in RECORDS[name].fields}

    def clean(node: Any) -> Any:
        if isinstance(node, dict):
            pairs = (
                node.items()
                if "kind" not in node
                else ((k, v) for k, v in node.items() if k in fields)
            )
            return {k: clean(v) for k, v in pairs}
        if isinstance(node, list):
            return [clean(v) for v in node]
        return node

    result: dict[str, Any] = clean(tree)
    return result


@pytest.mark.fuzz
@given(
    ops=st.lists(
        st.tuples(
            st.sampled_from(("move", "resize", "add", "rule")),
            st.integers(min_value=0, max_value=20),
            st.integers(min_value=0, max_value=255),
        ),
        min_size=1,
        max_size=4,
    )
)
def test_mutated_valid_documents_round_trip_all_formats(ops: list[tuple[str, int, int]]) -> None:
    codec = Codec(lazy.load)
    draft = Draft(_base_tree())
    ctx = context_for(draft, Row("commands", "c"))
    current = draft
    for action, n, value in ops:
        try:
            if action == "move":
                items = visual_items(current.tree(), ctx)
                key = items[n % len(items)].key
                current = move_block(current, ctx, key, None) or current
            elif action == "resize":
                consts = [
                    it
                    for it in visual_items(current.tree(), ctx)
                    if it.block.get("kind") in ("const", "raw")
                ]
                target = consts[n % len(consts)].key
                current = resize_block(current, ctx, target, value % 6, value % 256) or current
            elif action == "add":
                current, _ = insert_block(current, ctx, "raw", after_key="pre")
            else:
                current = set_byte_rule(current, ctx, value % 4, value, stage="wire") or current
        except Invalid:
            continue
        try:
            doc = codec.validate(current.tree())
        except Exception:
            continue
        for fmt in ("json", "yaml", "ini"):
            encoded = codec.encode(doc, fmt)
            decoded = codec.decode(encoded, fmt)
            assert decoded.digest == doc.digest


class BlockUndoMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.draft = Draft(_base_tree())
        self.document: Document[Draft] = Document(self.draft)
        self.history = QtHistory(lambda label, _: label)
        self.snaps: list[Draft] = [self.draft]
        self.index = 0
        self.serial = 0
        self.ctx = context_for(self.draft, Row("commands", "c"))

    def teardown(self) -> None:
        stack = self.history.stack
        stack.clear()
        shiboken6.delete(stack)

    def commit(self, updated: Draft | None) -> None:
        if updated is None:
            return
        cmd = EditCommand(self.document, updated, "editor.block_edit")
        self.history.push(cmd)
        assert self.document.snapshot.tree() == updated.tree()
        self.snaps[self.index + 1 :] = [self.document.snapshot]
        self.index += 1

    def current_draft(self) -> Draft:
        return self.document.snapshot

    @rule()
    def add_raw(self) -> None:
        self.serial += 1
        d, _ = insert_block(
            self.current_draft(), self.ctx, "raw", after_key=None, block_id=f"r{self.serial}"
        )
        self.commit(d)

    @rule(n=st.integers(min_value=0, max_value=100), data=st.binary(min_size=0, max_size=5))
    def resize_raw(self, n: int, data: bytes) -> None:
        items = [
            it
            for it in visual_items(self.current_draft().tree(), self.ctx)
            if it.block.get("kind") in ("const", "raw")
        ]
        if items:
            key = items[n % len(items)].key
            self.commit(resize_block(self.current_draft(), self.ctx, key, len(data), fill=0x11))

    @rule(offset=st.integers(min_value=0, max_value=20))
    def split_or_raw(self, offset: int) -> None:
        d = self.current_draft()
        items = [
            it
            for it in visual_items(d.tree(), self.ctx)
            if it.block.get("kind") in ("const", "raw")
            and len(str(it.block.get("bytes", "")).split()) >= 2
        ]
        if items:
            self.commit(split_block(d, self.ctx, items[offset % len(items)].key, 1))

    @rule(n=st.integers(min_value=0, max_value=20))
    def merge_pair(self, n: int) -> None:
        d = self.current_draft()
        items = visual_items(d.tree(), self.ctx)
        cands = [
            (items[i].key, items[i + 1].key)
            for i in range(len(items) - 1)
            if items[i].container == items[i + 1].container
            and items[i].block.get("kind") in ("const", "raw")
            and items[i + 1].block.get("kind") in ("const", "raw")
        ]
        if cands:
            a, b = cands[n % len(cands)]
            self.commit(merge_blocks(d, self.ctx, a, b))

    @rule(n=st.integers(min_value=0, max_value=30))
    def move_any(self, n: int) -> None:
        d = self.current_draft()
        items = visual_items(d.tree(), self.ctx)
        if items:
            key = items[n % len(items)].key
            before = items[(n + 3) % (len(items) + 1)].key if (n + 3) < len(items) else None
            self.commit(move_block(d, self.ctx, key, before))

    @rule(raw=st.binary(min_size=1, max_size=3))
    def hex_field(self, raw: bytes) -> None:
        d = self.current_draft()
        key = "f8" if len(raw) == 1 else ("f16" if len(raw) == 2 else "pre")
        try:
            self.commit(hex_edit(d, self.ctx, key, format_hex(raw)))
        except Invalid:
            pass

    @rule(value=st.integers(min_value=0, max_value=255))
    def byte_rule(self, value: int) -> None:
        d = self.current_draft()
        proto = Projection().project(d.tree())
        frame = build(resolve(proto, "c"), trace=True)
        if frame.wire:
            self.commit(set_byte_rule(d, self.ctx, value % len(frame.wire), value, stage="wire"))

    @rule()
    def reset_one(self) -> None:
        self.commit(reset_block(self.current_draft(), self.ctx, "pre"))

    @rule()
    def undo(self) -> None:
        if self.history.stack.canUndo():
            self.history.stack.undo()
            self.index = max(0, self.index - 1)

    @rule()
    def redo(self) -> None:
        if self.history.stack.canRedo():
            self.history.stack.redo()
            self.index = min(len(self.snaps) - 1, self.index + 1)

    @invariant()
    def model_history_and_hex_agree(self) -> None:
        current = self.current_draft()
        assert current.tree() == self.snaps[self.index].tree()
        assert self.history.stack.index() == self.index
        assert self.history.stack.canUndo() == (self.index > 0)
        assert self.history.stack.canRedo() == (self.index < len(self.snaps) - 1)
        assert self.history.stack.count() == len(self.snaps) - 1

        proto = Projection().project(current.tree())
        resolved = resolve(proto, "c")
        assert resolved.issues == (), resolved.issues
        frame = build(resolved, trace=True)
        rule_ids = {r.id for r in resolved.rules}
        assert all(i.code == "frame.error.size" and i.path in rule_ids for i in frame.issues), (
            frame.issues
        )
        assert effective_ids_unique(current.tree(), self.ctx)
        view = build_canvas_view(current.tree(), self.ctx, None, 3)
        assert view.wire_data == b""  # explicit no-frame view is honest
        from protobench.application.protocol_editor import Checked

        checked = Checked("", (), frame, (), resolved, "c")
        traced_view = build_canvas_view(current.tree(), self.ctx, checked, 3)
        assert traced_view.concatenated_wire() == frame.wire
        assert traced_view.hex_text == frame.wire.hex(" ").upper()
        assert traced_view.stage_data == frame.wire


def effective_ids_unique(tree: dict[str, Any], ctx: Any) -> bool:
    slots = effective_slots(tree, ctx).slots
    slot_ids = [b["id"] for b in slots]
    children = [c.get("id") for c in tree["commands"][0].get("payload", [])]
    return (
        len(slot_ids) == len(set(slot_ids))
        and valid_layout_ids(slot_ids)
        and len(children) == len(set(children))
        and not (set(slot_ids) & set(children))
    )


def valid_layout_ids(ids: list[str]) -> bool:
    return all(valid_id(i) for i in ids)


TestBlockUndoMachine = BlockUndoMachine.TestCase
