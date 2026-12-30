"""Qt-free view model for the interactive block canvas (AD 3.3, UX50, UX54-55)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from protobench_ui.application.frame_blocks import (
    LayoutContext,
    VisualItem,
    effective_slots,
    format_hex,
    logical_block_bytes,
    visual_items,
)
from protobench_ui.application.protocol_editor import Checked
from protobench_storage.formats.descriptors import Tree
from protobench_frames.frame.buffer import ByteOrigin
from protobench_frames.frame.builder import BuiltFrame
from protobench_frames.model.types import Invalid

STAGE_SNAPSHOTS = ("computed", "framed", "escape", "wire")
type MetaSlices = tuple[
    dict[str, bytes],
    dict[str, int],
    dict[str, tuple[bool, ...]],
    dict[str, tuple[str, ...]],
    dict[str, str],
]


@dataclass(frozen=True, slots=True)
class BlockCell:
    id: str
    kind: str
    scope: str
    block_scope: str
    inherited: bool
    overridden: bool
    overridden_props: tuple[str, ...]
    enabled: bool
    is_payload_child: bool
    slot_id: str
    structural: bool
    data: bytes
    wire: bytes
    start: int
    rules: tuple[bool, ...]
    rule_ids: tuple[str, ...]
    covered: bool
    range_from: str
    range_to: str
    summary: str
    logical: bytes = b""
    provenance: tuple[tuple[int, str, str], ...] = ()
    origin_counts: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class CanvasView:
    cells: tuple[BlockCell, ...]
    stage_data: bytes
    wire_data: bytes
    hex_text: str
    read_only: bool = False

    def concatenated_wire(self) -> bytes:
        return b"".join(c.wire for c in self.cells if c.enabled)


def stage_bytes(frame: BuiltFrame, stage: int) -> bytes:
    index = max(0, min(3, int(stage)))
    name = STAGE_SNAPSHOTS[index]
    found = next((s for s in frame.stages if s.stage == name), None)
    if found is not None:
        return found.data
    return frame.wire if index == 3 else frame.logical


def _snapshot_origins(frame: BuiltFrame, stage: int) -> tuple[ByteOrigin, ...]:
    index = max(0, min(3, int(stage)))
    name = STAGE_SNAPSHOTS[index]
    found = next((s for s in frame.stages if s.stage == name), None)
    if found is not None and len(found.origins) == len(found.data):
        return found.origins
    if index == 3 and len(frame.origins) == len(frame.wire):
        return frame.origins
    return ()


def _summary(block: Tree, data: bytes, example: Tree) -> str:
    kind = block.get("kind")
    if kind in ("const", "raw", "code"):
        return format_hex(data[:8])
    if kind == "length":
        return str(block.get("size", ""))
    if kind == "checksum":
        algorithm = block.get("algorithm", "")
        return algorithm if isinstance(algorithm, str) else "CRC"
    if "param" in block and block["param"] is not None:
        param = str(block["param"])
        return str(example.get(param, param))
    if "expr" in block and block["expr"] is not None:
        return str(block["expr"])[:40]
    value = block.get("value")
    if isinstance(value, str):
        return value
    return "" if value is None else str(value)


def _slices(
    data: bytes, origins: tuple[ByteOrigin, ...], owner_map: dict[str, str], keys: list[str]
) -> MetaSlices:
    by_key: dict[str, list[int]] = {k: [] for k in keys}
    scopes: dict[str, str] = {}
    for pos, origin in enumerate(origins):
        owner = owner_map.get(origin.block)
        if owner is not None and owner in by_key:
            by_key[owner].append(pos)
            scopes.setdefault(owner, origin.scope)
    sliced: dict[str, bytes] = {}
    starts: dict[str, int] = {}
    flags: dict[str, tuple[bool, ...]] = {}
    rule_ids: dict[str, tuple[str, ...]] = {}
    cursor = 0
    for key in keys:
        positions = by_key[key]
        if positions:
            lo, hi = positions[0], positions[-1] + 1
            meta = origins[lo:hi]
            starts[key] = lo
            cursor = hi
            sliced[key] = data[lo:hi]
            flags[key] = tuple(o.rule is not None or o.added for o in meta)
            rule_ids[key] = tuple(dict.fromkeys(o.rule for o in meta if o.rule is not None))
        else:
            starts[key] = cursor
            sliced[key] = b""
            flags[key] = ()
            rule_ids[key] = ()
    return sliced, starts, flags, rule_ids, scopes


def _covered_slots(tree: Tree, ctx: LayoutContext, coverage_id: str) -> frozenset[str]:
    if not coverage_id:
        return frozenset()
    slots = effective_slots(tree, ctx).slots
    ids = [str(s.get("id")) for s in slots]
    if coverage_id not in ids:
        return frozenset()
    rng = slots[ids.index(coverage_id)].get("range")
    if not isinstance(rng, dict):
        return frozenset()
    span = cast(Tree, rng)
    _ = span
    start, end = cast(Tree, rng).get("from"), cast(Tree, rng).get("to")
    if start not in ids or end not in ids:
        return frozenset()
    lo, hi = ids.index(start), ids.index(end)
    return frozenset(ids[lo : hi + 1]) if lo <= hi else frozenset()


def _response_view(checked: Checked) -> CanvasView:
    resolved = checked.resolved
    cells: list[BlockCell] = []
    for b in (resolved.response or ()) if resolved is not None else ():
        rng = getattr(b, "range", None)
        size = getattr(b, "size", None)
        cells.append(
            BlockCell(
                b.id,
                b.kind,
                "command",
                "command",
                False,
                False,
                (),
                True,
                False,
                b.id,
                False,
                b"",
                b"",
                0,
                (),
                (),
                False,
                getattr(rng, "start", "") or "",
                getattr(rng, "end", "") or "",
                str(size) if size is not None else "",
            )
        )
    return CanvasView(tuple(cells), b"", b"", "", True)


def _owner_map(tree: Tree, ctx: LayoutContext, items: tuple[VisualItem, ...]) -> dict[str, str]:
    owner_map: dict[str, str] = {it.key: it.key for it in items}
    expanded = any(it.container == "payload" for it in items)
    if expanded:
        return owner_map
    slot_item = next((it for it in items if it.block.get("kind") == "payload"), None)
    if slot_item is None:
        return owner_map
    commands = cast(list[Tree], tree.get("commands", ()))
    for cmd in commands:
        if cmd.get("id") == ctx.command_id:
            children = cast(list[Tree], cmd.get("payload", ()))
            for child in children:
                cid = str(child.get("id", ""))
                if cid:
                    owner_map[cid] = slot_item.key
    return owner_map


def _tree_obj(value: object) -> Tree | None:
    return cast(Tree, value) if isinstance(value, dict) else None


def _base_blocks(tree: Tree) -> dict[str, Tree]:
    defaults = _tree_obj(tree.get("defaults"))
    layout = _tree_obj(defaults.get("layout")) if defaults is not None else None
    raw_blocks = layout.get("blocks") if layout is not None else None
    items = cast(list[object], raw_blocks) if isinstance(raw_blocks, list) else []
    result: dict[str, Tree] = {}
    for raw in items:
        item = _tree_obj(raw)
        if item is not None and isinstance(item.get("id"), str):
            result[str(item["id"])] = item
    return result


def _provenance_state(it: VisualItem, base: dict[str, Tree]) -> tuple[bool, tuple[str, ...]]:
    if it.container == "payload":
        return False, ()
    base_block = base.get(it.slot_id)
    if base_block is None:
        return True, it.overridden_props
    keys = (set(it.block) | set(base_block)) - {"id", "kind"}
    diff = tuple(sorted(k for k in keys if it.block.get(k) != base_block.get(k)))
    overridden = it.block.get("kind") != base_block.get("kind") or bool(diff) or it.structural
    return overridden, diff or it.overridden_props


def _logical_slices(
    checked: Checked | None,
    owner_map: dict[str, str],
    keys: list[str],
    expr_keys: set[str] | None = None,
) -> dict[str, bytes]:
    if checked is None:
        return {}
    out: dict[str, bytes] = {}
    snap = next((s for s in checked.frame.stages if s.stage == "encode"), None)
    if snap is not None and len(snap.origins) == len(snap.data):
        out.update(_slices(snap.data, snap.origins, owner_map, keys)[0])
    if expr_keys:
        csnap = next((s for s in checked.frame.stages if s.stage == "computed"), None)
        if csnap is not None and len(csnap.origins) == len(csnap.data):
            for key in expr_keys:
                if key not in keys:
                    continue
                vals = bytes(
                    csnap.data[i]
                    for i, o in enumerate(csnap.origins)
                    if owner_map.get(o.block) == key and o.rule is None and not o.added
                )
                if vals:
                    out[key] = vals
    return out


def build_canvas_view(
    tree: Tree,
    ctx: LayoutContext,
    checked: Checked | None,
    stage: int,
    coverage_id: str = "",
    reply: bool = False,
) -> CanvasView:
    if reply:
        return _response_view(checked or Checked("", ()))
    wire_data = checked.frame.wire if checked is not None else b""
    stage_data = stage_bytes(checked.frame, stage) if checked is not None else b""
    items = visual_items(tree, ctx)
    keys = [it.key for it in items]
    owner_map = _owner_map(tree, ctx, items)
    origins = _snapshot_origins(checked.frame, stage) if checked is not None else ()
    wire_origins = checked.frame.origins if checked is not None else ()
    if len(origins) != len(stage_data):
        origins = ()
    if len(wire_origins) != len(wire_data):
        wire_origins = ()
    sliced, starts, flags, rule_ids, byte_scopes = _slices(stage_data, origins, owner_map, keys)
    wire_sliced = _slices(wire_data, wire_origins, owner_map, keys)[0]

    example: Tree = {}
    for cmd in cast(list[Tree], tree.get("commands", ())):
        if cmd.get("id") == ctx.command_id and isinstance(cmd.get("example"), dict):
            example = cast(Tree, cmd["example"])
    covered = _covered_slots(tree, ctx, coverage_id)
    base = _base_blocks(tree)
    expr_keys = {it.key for it in items if it.block.get("expr") is not None}
    logical_sliced = _logical_slices(checked, owner_map, keys, expr_keys)
    cells: list[BlockCell] = []
    for it in items:
        enabled = bool(it.block.get("enabled", True))
        overridden, ov_props = _provenance_state(it, base)
        rng = it.block.get("range")
        rng_from = str(cast(Tree, rng).get("from", "")) if isinstance(rng, dict) else ""
        rng_to = str(cast(Tree, rng).get("to", "")) if isinstance(rng, dict) else ""
        data = sliced[it.key] if enabled else b""
        kind = str(it.block.get("kind", ""))
        logical = logical_sliced.get(it.key, b"") if enabled else b""
        meta = (
            origins[starts[it.key] : starts[it.key] + len(data)]
            if enabled and len(origins) == len(stage_data)
            else ()
        )
        prov = tuple(
            (starts[it.key] + off, o.scope, o.rule or "")
            for off, o in enumerate(meta)
            if o.rule is not None or o.added
        )
        counts: dict[str, int] = {}
        for o in meta:
            counts[o.scope] = counts.get(o.scope, 0) + 1
        if not logical and kind in ("const", "raw", "field", "address"):
            try:
                logical = logical_block_bytes(tree, ctx, it.key, checked)
            except Invalid:
                logical = b""
        cells.append(
            BlockCell(
                it.key,
                kind,
                byte_scopes.get(it.key, it.scope),
                it.scope,
                it.inherited,
                overridden,
                ov_props,
                enabled,
                it.container == "payload",
                it.slot_id,
                it.structural,
                data,
                wire_sliced[it.key] if enabled else b"",
                starts[it.key],
                flags[it.key] if enabled else (),
                rule_ids[it.key] if enabled else (),
                it.slot_id in covered,
                rng_from,
                rng_to,
                _summary(it.block, data, example),
                logical,
                prov,
                tuple(counts.items()),
            )
        )
    return CanvasView(tuple(cells), stage_data, wire_data, format_hex(stage_data), False)
