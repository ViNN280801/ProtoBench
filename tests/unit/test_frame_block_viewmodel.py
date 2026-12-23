"""Qt-free block canvas view model grouping engine trace bytes into block cells."""

from __future__ import annotations

from pathlib import Path

from protobench import lazy
from protobench.application.frame_blocks import (
    context_for,
    move_block,
    set_byte_rule,
    set_block_props,
)
from protobench.application.protocol_editor import Draft, Row
from protobench.infrastructure.protocol_editor import EditorFiles
from protobench.presentation.viewmodels.frame_blocks import build_canvas_view, stage_bytes


def fixture_draft() -> Draft:
    return Draft(
        {
            "format": "protobench.protocol",
            "format_version": 1,
            "app": {"version": "0.1.0.0"},
            "protocol": {"id": "vm", "name": "VM"},
            "defaults": {
                "layout": {
                    "blocks": [
                        {"id": "pre", "kind": "const", "bytes": "02"},
                        {"id": "code", "kind": "code"},
                        {
                            "id": "crc",
                            "kind": "checksum",
                            "algorithm": "SUM8",
                            "range": {"from": "code", "to": "code"},
                        },
                        {"id": "body", "kind": "payload"},
                        {"id": "off", "kind": "const", "bytes": "99", "enabled": False},
                    ]
                }
            },
            "commands": [
                {
                    "id": "a",
                    "name": "A",
                    "code": "10",
                    "payload": [{"id": "v1", "kind": "field", "type": "u16", "value": 258}],
                }
            ],
        }
    )


def test_stage_bytes_and_cells_match_wire_and_provenance(tmp_path: Path) -> None:
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "lib")
    draft = fixture_draft()
    ctx = context_for(draft, Row("commands", "a"))
    checked = files.check(draft, "a", None)
    assert checked.frame.issues == ()
    for stage in range(4):
        view = build_canvas_view(draft.tree(), ctx, checked, stage)
        expected_bytes = stage_bytes(checked.frame, stage)
        assert view.stage_data == expected_bytes
        assert view.wire_data == checked.frame.wire
        assert b"".join(c.data for c in view.cells if c.enabled) == expected_bytes
        if stage == 3:
            assert b"".join(c.wire for c in view.cells if c.enabled) == checked.frame.wire
            assert view.hex_text == expected_bytes.hex(" ").upper()

    view = build_canvas_view(draft.tree(), ctx, checked, 3)
    keys = [c.id for c in view.cells]
    assert keys == ["pre", "code", "crc", "v1", "off"]
    disabled = view.cells[-1]
    assert not disabled.enabled and disabled.data == b""
    v1 = next(c for c in view.cells if c.id == "v1")
    assert v1.kind == "field" and v1.scope == "command" and not v1.inherited
    assert v1.data == bytes.fromhex("01 02")
    assert v1.summary == "258"


def test_overridden_look_byte_rules_and_coverage_and_missing_check(tmp_path: Path) -> None:
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "lib")
    draft = fixture_draft()
    ctx = context_for(draft, Row("commands", "a"))
    edited = move_block(draft, ctx, "crc", "pre")
    assert edited is not None
    ruled = set_byte_rule(edited, ctx, 0, 0x5B, stage="wire")
    assert ruled is not None
    ranged = set_block_props(ruled, ctx, "crc", {"range": {"from": "code", "to": "body"}})
    assert ranged is not None
    patched = set_block_props(ranged, ctx, "pre", {"bytes": "AA"})
    assert patched is not None
    checked = files.check(patched, "a", None)
    view = build_canvas_view(patched.tree(), ctx, checked, 3, coverage_id="crc")
    assert view.wire_data == checked.frame.wire
    assert view.cells[0].id == "crc" or view.cells[0].overridden
    pre = next(c for c in view.cells if c.id == "pre")
    assert pre.overridden and "bytes" in pre.overridden_props and pre.inherited
    assert pre.data == b"\xaa" and not pre.rules[0]
    crc_cell = next(c for c in view.cells if c.id == "crc")
    assert crc_cell.structural or crc_cell.overridden
    assert crc_cell.data and crc_cell.data[0] == 0x5B and crc_cell.rules[0]
    assert crc_cell.range_from == "code" and crc_cell.range_to == "body"
    assert crc_cell.covered is False
    assert any(c.covered and c.id in ("code", "v1") for c in view.cells)

    # Error result without trace still shows layout cards from the tree.
    broken = build_canvas_view(patched.tree(), ctx, None, 3, coverage_id="crc")
    assert [c.id for c in broken.cells] == [c.id for c in view.cells]
    assert broken.stage_data == b""
    assert broken.read_only is False


def test_response_direction_produces_read_only_layout_cards(tmp_path: Path) -> None:
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "lib")
    draft = fixture_draft()
    row = Row("commands", "a")
    from protobench.application.protocol_editor import Draft as AppDraft

    updated = draft.change(
        row,
        "response",
        {
            "match": {"mode": "echo"},
            "layout": {
                "blocks": [
                    {"id": "rcode", "kind": "code"},
                    {"id": "rval", "kind": "field", "type": "u8"},
                ]
            },
        },
    )
    assert isinstance(updated, AppDraft)
    ctx = context_for(updated, row)
    checked = files.check(updated, "a", None)
    view = build_canvas_view(updated.tree(), ctx, checked, 3, reply=True)
    assert view.read_only is True
    assert [c.id for c in view.cells] == ["rcode", "rval"]
    assert all(c.data == b"" for c in view.cells)


def test_rev1_logical_bytes_and_override_provenance(tmp_path: Path) -> None:
    from protobench.application.frame_blocks import LayoutContext

    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "lib")
    draft = fixture_draft()
    tree = draft.tree()
    tree["defaults"]["escaping"] = {"enabled": True, "preset": "hdlc"}
    tree["defaults"]["rules"] = [
        {"id": "wr", "op": "set", "stage": "wire", "index": 4, "value": "FF"}
    ]
    blocks = tree["defaults"]["layout"]["blocks"]
    blocks[0] = {"id": "pre", "kind": "const", "bytes": "5B"}
    tree["defaults"]["layout"]["blocks"] = blocks
    tree["groups"] = [
        {
            "id": "g",
            "name": "G",
            "overrides": {
                "layout": [{"id": "go1", "op": "set", "block": "pre", "props": {"bytes": "7E"}}]
            },
        }
    ]
    tree["commands"][0]["group"] = "g"
    tree["commands"][0]["payload"] = [{"id": "v1", "kind": "field", "type": "u16", "value": 0x7E12}]
    d = Draft(tree)
    ctx = context_for(d, Row("commands", "a"))
    checked = files.check(d, "a", None)
    assert checked.frame.issues == ()
    view = build_canvas_view(d.tree(), ctx, checked, 3)
    pre = next(c for c in view.cells if c.id == "pre")
    assert pre.logical == b"\x7e"
    v1 = next(c for c in view.cells if c.id == "v1")
    assert v1.logical == b"\x7e\x12"
    assert v1.logical != v1.data or b"\xff" not in v1.logical

    cmd_ctx = LayoutContext("a", "g", "command")
    gview = build_canvas_view(d.tree(), cmd_ctx, checked, 3)
    gpre = next(c for c in gview.cells if c.id == "pre")
    assert gpre.inherited and gpre.overridden
    child = next(c for c in gview.cells if c.id == "v1")
    assert not child.overridden
