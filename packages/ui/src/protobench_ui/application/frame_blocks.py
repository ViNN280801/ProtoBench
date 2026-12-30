"""Immutable frame block operations on the W13 tree.

Every function returns a new :class:`Draft` (or ``None`` for a no-op) and never mutates
the input tree. One call produces one document snapshot, so the caller's history push
gives one undo step per committed edit (A58). Extras on blocks and operations survive.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Any, cast

from protobench_ui.application.protocol_editor import Checked, Draft, Row
from protobench_frames.expr import Value
from protobench_storage.formats.descriptors import CHOICES, RECORDS, Tree
from protobench_storage.formats.document import FormatError
from protobench_storage.formats.project import Projection, literal_count
from protobench_frames.model.layout import MAX_FRAME, Field, Order, Size
from protobench_frames.model.types import Invalid, bounded, decode, encode
from protobench_frames.resolve.layout import valid_id
from protobench_core.validation import issue
from protobench_frames.frame.buffer import Snapshot
from protobench_frames.model.protocol import Overrides
from protobench_frames.model.rules import ByteRule, InsertBytes, RemoveBytes, SetByte

SCOPES = ("protocol", "group", "command")
SCOPE_RANK = {"protocol": 0, "variant": 1, "group": 2, "command": 3, "send": 4}
RULE_STAGES = ("logical", "framed", "wire")
BLOCK_KINDS = tuple(CHOICES["Block"][1])
_BLOCK_RECORDS = tuple(RECORDS[name] for name in CHOICES["Block"][1].values())
KNOWN_BLOCK_KEYS = frozenset(m.name for rec in _BLOCK_RECORDS for m in rec.fields)
PROP_NAMES = KNOWN_BLOCK_KEYS - {"id", "kind"}
DEFAULT_SIZES = (1, 2, 4)


@dataclass(frozen=True, slots=True)
class LayoutContext:
    command_id: str
    group_id: str = ""
    scope: str = "command"
    variant: str | None = None


@dataclass(frozen=True, slots=True)
class Effective:
    slots: tuple[Tree, ...]
    block_scopes: dict[str, str]
    prop_scopes: dict[str, dict[str, str]]
    target_ops: tuple[Tree, ...] = ()


@dataclass(frozen=True, slots=True)
class VisualItem:
    key: str
    slot_id: str
    container: str
    block: Tree
    scope: str
    inherited: bool
    overridden_props: tuple[str, ...] = ()
    structural: bool = False


def _as_tree(value: object) -> Tree | None:
    return cast(Tree, value) if isinstance(value, dict) else None


def _records(tree: Mapping[str, Any], section: str) -> list[Tree]:
    raw = tree.get(section)
    if not isinstance(raw, list):
        return []
    return [t for item in cast(list[object], raw) if (t := _as_tree(item)) is not None]


def _command(tree: Mapping[str, Any], cid: str) -> Tree | None:
    return next((c for c in _records(tree, "commands") if c.get("id") == cid), None)


def _group(tree: Mapping[str, Any], gid: str) -> Tree | None:
    return next((g for g in _records(tree, "groups") if g.get("id") == gid), None)


def _overrides(record: Tree | None) -> Tree:
    if record is None:
        return {}
    return _as_tree(record.get("overrides")) or {}


def _variant_overrides(tree: Mapping[str, Any], variant: str | None) -> Tree | None:
    if variant is None:
        return None
    found = next((v for v in _records(tree, "variants") if v.get("id") == variant), None)
    return _overrides(found) if found is not None else None


def _valid_variant(tree: Mapping[str, Any], variant: str | None) -> str | None:
    if variant is None:
        return None
    return variant if _variant_overrides(tree, variant) is not None else None


def _default_command(tree: Mapping[str, Any], group_id: str = "") -> str:
    commands = _records(tree, "commands")
    if group_id:
        local = [c for c in commands if c.get("group") == group_id]
        if not local:
            return ""
        local_chosen = next((c for c in local if c.get("direction") != "unsolicited"), local[0])
        return str(local_chosen.get("id", ""))
    choice: Tree | None = next(
        (c for c in commands if c.get("direction") != "unsolicited"),
        commands[0] if commands else None,
    )
    return str(choice.get("id", "")) if choice is not None else ""


def context_for(
    draft: Draft, row: Row, target: str = "", variant: str | None = None
) -> LayoutContext:
    """Edit context for a selected table row and optional scope switch target."""
    tree = draft.record(Row())
    command = _command(tree, row.key) if row.section == "commands" else None
    group_id = ""
    if command is not None:
        group_id = str(command.get("group") or "")
    elif row.section == "groups" and _group(tree, row.key) is not None:
        group_id = row.key

    group_exists = _group(tree, group_id) is not None
    allowed: tuple[str, ...]
    if command is not None:
        allowed = ("command", "group", "protocol") if group_exists else ("command", "protocol")
        default = "command"
    elif group_id and _group(tree, group_id) is not None:
        allowed = ("group", "protocol")
        default = "group"
    else:
        allowed = ("protocol",)
        default = "protocol"
    scope = target if target in allowed else default

    if scope == "command" and command is not None:
        cid = row.key
    elif command is not None:
        cid = row.key
    else:
        cid = _default_command(tree, group_id if scope == "group" else "")
        if scope == "command":
            scope = "protocol"
    return LayoutContext(cid, group_id, scope, _valid_variant(tree, variant))


def scope_row(ctx: LayoutContext) -> Row:
    if ctx.scope == "group":
        return Row("groups", ctx.group_id)
    if ctx.scope == "command":
        return Row("commands", ctx.command_id)
    return Row()


def _applied_layers(tree: Tree, ctx: LayoutContext, parent: bool) -> list[tuple[str, Tree | None]]:
    layers: list[tuple[str, Tree | None]] = [("protocol", None)]
    v_over = _variant_overrides(tree, ctx.variant)
    if v_over is not None and ctx.scope != "protocol":
        layers.append(("variant", v_over))
    if ctx.scope in ("group", "command"):
        g_over = _overrides(_group(tree, ctx.group_id)) if ctx.group_id else {}
        layers.append(("group", g_over))
    if ctx.scope == "command":
        layers.append(("command", _overrides(_command(tree, ctx.command_id))))
    if parent and len(layers) > 1:
        layers.pop()
    return layers


def _apply_one(
    slots: list[Tree],
    op: Tree,
    scope: str,
    block_scopes: dict[str, str],
    prop_scopes: dict[str, dict[str, str]],
) -> None:
    kind = op.get("op")
    ids = [b.get("id") for b in slots]
    if kind == "insert":
        block = _as_tree(op.get("block"))
        if block is None or not valid_id(str(block.get("id", ""))):
            return
        bid = str(block["id"])
        after = op.get("after")
        if bid in ids or (after is not None and (after == bid or after not in ids)):
            return
        item = deepcopy(block)
        slots.insert(0 if after is None else ids.index(after) + 1, item)
        block_scopes[bid] = scope
        prop_scopes[bid] = {k: scope for k in item if k not in ("id", "kind")}
        return
    target = op.get("block")
    if not isinstance(target, str) or target not in ids:
        return
    index = ids.index(target)
    if kind == "remove":
        del slots[index]
        block_scopes.pop(target, None)
        prop_scopes.pop(target, None)
    elif kind == "move":
        after = op.get("after")
        candidate = slots.pop(index)
        rest_ids = ids[:index] + ids[index + 1 :]
        if after is not None and (after == target or after not in rest_ids):
            slots.insert(index, candidate)
            return
        slots.insert(0 if after is None else rest_ids.index(after) + 1, candidate)
    elif kind == "set":
        props = _as_tree(op.get("props"))
        if props:
            for k, v in props.items():
                if v is None:
                    slots[index].pop(k, None)
                else:
                    slots[index][k] = deepcopy(v)
                prop_scopes.setdefault(target, {})[k] = scope


def _block_list(value: object) -> list[Tree]:
    if not isinstance(value, list):
        return []
    return [item for raw in cast(list[object], value) if (item := _as_tree(raw)) is not None]


def effective_slots(tree: Tree, ctx: LayoutContext, *, parent: bool = False) -> Effective:
    """Effective layout slots and provenance after patches up to the context scope."""
    defaults = _as_tree(tree.get("defaults")) or {}
    layout = _as_tree(defaults.get("layout")) or {}
    raw_base = layout.get("blocks")
    base_list = cast(list[object], raw_base) if isinstance(raw_base, list) else []
    slots: list[Tree] = []
    for raw_block in base_list:
        item = _as_tree(raw_block)
        if item is not None:
            slots.append(deepcopy(item))
    block_scopes: dict[str, str] = {
        str(b["id"]): "protocol" for b in slots if isinstance(b.get("id"), str)
    }
    prop_scopes: dict[str, dict[str, str]] = {bid: {} for bid in block_scopes}
    layers = _applied_layers(tree, ctx, parent)
    for scope, over in layers[1:]:
        assert over is not None
        detached = _as_tree(over.get("detached_layout"))
        if detached is not None:
            slots = _block_list(detached.get("blocks"))
            block_scopes = {str(b["id"]): scope for b in slots if isinstance(b.get("id"), str)}
            prop_scopes = {bid: {} for bid in block_scopes}
        ops = over.get("layout")
        if isinstance(ops, list):
            for raw_op in cast(list[object], ops):
                op = _as_tree(raw_op)
                if op is not None:
                    _apply_one(slots, op, scope, block_scopes, prop_scopes)
    target_ops: tuple[Tree, ...] = ()
    if not parent and ctx.scope != "protocol":
        target_ops = tuple(_block_list(_overrides_for_scope(tree, ctx).get("layout")))
    return Effective(tuple(slots), block_scopes, prop_scopes, target_ops)


def _overrides_for_scope(tree: Mapping[str, Any], ctx: LayoutContext) -> Tree:
    if ctx.scope == "group":
        return _overrides(_group(tree, ctx.group_id))
    if ctx.scope == "command":
        return _overrides(_command(tree, ctx.command_id))
    return {}


def _payload_container(tree: Tree, ctx: LayoutContext, eff: Effective) -> Tree | None:
    if ctx.scope != "command":
        return None
    command = _command(tree, ctx.command_id)
    if command is None or not command.get("payload"):
        return None
    enabled_slots = [s for s in eff.slots if s.get("kind") == "payload" and s.get("enabled", True)]
    slot_ids = {s.get("id") for s in eff.slots}
    payload = _block_list(command.get("payload"))
    if len(enabled_slots) != 1 or any(c.get("id") in slot_ids for c in payload):
        return None
    return enabled_slots[0]


def visual_items(
    tree: Tree, ctx: LayoutContext, expand_payload: bool | None = None
) -> tuple[VisualItem, ...]:
    eff = effective_slots(tree, ctx)
    command = _command(tree, ctx.command_id)
    payload = _block_list(command.get("payload")) if command is not None else []
    slot = _payload_container(tree, ctx, eff)
    expand = ctx.scope == "command" if expand_payload is None else expand_payload
    rank = SCOPE_RANK.get(ctx.scope, 0)
    move_targets = {op.get("block") for op in eff.target_ops if op.get("op") == "move"}
    result: list[VisualItem] = []
    for slot_block in eff.slots:
        sid = str(slot_block.get("id", ""))
        if expand and slot is not None and slot_block is slot and payload:
            for child in payload:
                result.append(
                    VisualItem(
                        str(child["id"]),
                        sid,
                        "payload",
                        child,
                        "command",
                        SCOPE_RANK["command"] < rank,
                        (),
                        False,
                    )
                )
            continue
        scope = eff.block_scopes.get(sid, "protocol")
        props = tuple(sorted(k for k, s in eff.prop_scopes.get(sid, {}).items() if s == ctx.scope))
        structural = sid in move_targets or (ctx.scope != "protocol" and scope == ctx.scope)
        result.append(
            VisualItem(
                sid,
                sid,
                "layout",
                slot_block,
                scope,
                SCOPE_RANK.get(scope, 0) < rank,
                props,
                structural,
            )
        )
    return tuple(result)


def unique_id(taken: Iterable[str], base: str) -> str:
    used = set(taken)
    clean = re.sub(r"[^A-Za-z0-9_-]", "_", base).strip("_")[:64] or "block"
    if clean not in used:
        return clean
    n = 2
    while True:
        suffix = f"_{n}"
        candidate = clean[: 64 - len(suffix)] + suffix
        if candidate not in used:
            return candidate
        n += 1


def _op_id(existing: Iterable[Tree], hint: str = "op") -> str:
    return unique_id((str(op.get("id", "")) for op in existing), hint)


def _two_op_ids(existing: list[Tree]) -> tuple[str, str]:
    used = {str(op.get("id", "")) for op in existing}
    first = unique_id(used, "op")
    used.add(first)
    return first, unique_id(used, "op")


_PAIR_ID = re.compile(r"^(?:sp|mg)(?:_\d+)?_(?:[ab]|r\d+)$")


def _pair_stem(op: Mapping[str, Any]) -> str | None:
    op_id = op.get("id")
    if isinstance(op_id, str) and _PAIR_ID.fullmatch(op_id):
        return op_id.rsplit("_", 1)[0]
    return None


def _pair_ids(existing: list[Tree], prefix: str) -> tuple[str, str]:
    used = {str(op.get("id", "")) for op in existing}
    n = 0
    while True:
        stem = prefix if n == 0 else f"{prefix}_{n}"
        first, second = f"{stem}_a", f"{stem}_b"
        if first not in used and second not in used:
            return first, second
        n += 1


def _op_block_id(op: Mapping[str, Any]) -> str:
    raw = op.get("block")
    block = _as_tree(raw)
    if op.get("op") == "insert" and block is not None:
        return str(block.get("id", ""))
    return str(raw) if isinstance(raw, str) else ""


def _valid_pairs(ops: list[Tree]) -> dict[str, list[int]]:
    groups: dict[str, list[int]] = {}
    for i, op in enumerate(ops):
        stem = _pair_stem(op)
        if stem is not None:
            groups.setdefault(stem, []).append(i)
    return {
        stem: idxs
        for stem, idxs in groups.items()
        if len(idxs) >= 2
        and any(str(ops[i].get("id", "")) == f"{stem}_a" for i in idxs)
        and any(str(ops[i].get("id", "")) == f"{stem}_b" for i in idxs)
    }


def _coalesced_set(ops: list[Tree], key: str, props: Mapping[str, Any]) -> list[Tree]:
    last_boundary = -1
    for i, op in enumerate(ops):
        if _op_block_id(op) == key and (
            op.get("op") in ("remove", "insert") or _pair_stem(op) is not None
        ):
            last_boundary = i
    candidates = [
        i
        for i in range(last_boundary + 1, len(ops))
        if ops[i].get("op") == "set" and _op_block_id(ops[i]) == key and _pair_stem(ops[i]) is None
    ]
    merged: dict[str, Any] = {}
    for i in candidates:
        old_props = _as_tree(ops[i].get("props"))
        if old_props is not None:
            merged.update(old_props)
    merged.update(props)
    drop = set(candidates[:-1])
    out: list[Tree] = []
    for i, op in enumerate(ops):
        if i in drop:
            continue
        if i == (candidates[-1] if candidates else -1):
            updated = dict(op)
            updated["props"] = merged
            out.append(updated)
        else:
            out.append(op)
    if not candidates:
        out.append({"id": _op_id(ops), "op": "set", "block": key, "props": merged})
    return out


def _safe_hex_bytes(value: Any) -> bytes | None:
    if not isinstance(value, str):
        return None
    try:
        return parse_hex(value)
    except Invalid:
        return None


def can_split(block: Tree, container: str = "layout", scope: str = "command") -> str:
    if container == "payload" and scope != "command":
        return "blocks.reason.scope"
    kind = block.get("kind")
    if kind in ("field", "address"):
        return "blocks.reason.typed"
    if kind not in ("const", "raw"):
        return "blocks.reason.kind"
    raw = _safe_hex_bytes(block.get("bytes"))
    if raw is None:
        return "blocks.reason.kind"
    return "" if len(raw) >= 2 else "blocks.reason.small"


def can_merge(
    left: Tree,
    right: Tree | None,
    container: str = "layout",
    scope: str = "command",
    adjacent: bool = True,
) -> str:
    if container == "payload" and scope != "command":
        return "blocks.reason.scope"
    if right is None or not adjacent:
        return "blocks.reason.merge"
    if left.get("kind") not in ("const", "raw") or right.get("kind") not in ("const", "raw"):
        return (
            "blocks.reason.typed"
            if "field" in (left.get("kind"), right.get("kind"))
            else "blocks.reason.merge"
        )
    if left.get("enabled", True) != right.get("enabled", True):
        return "blocks.reason.merge"
    if left.get("representation", "binary") != right.get("representation", "binary"):
        return "blocks.reason.merge"
    a, b = _safe_hex_bytes(left.get("bytes")), _safe_hex_bytes(right.get("bytes"))
    if a is None or b is None or len(a) + len(b) > MAX_FRAME:
        return "blocks.reason.merge"
    return ""


def can_resize(block: Tree, container: str = "layout", scope: str = "command") -> str:
    if container == "payload" and scope != "command":
        return "blocks.reason.scope"
    kind = block.get("kind")
    if kind in ("const", "raw", "length"):
        return ""
    if kind in ("field", "address"):
        return "blocks.reason.typed"
    return "blocks.reason.resize"


def parse_hex(text: str, allow_empty: bool = True) -> bytes:
    if type(text) is not str or len(text) > MAX_FRAME * 4 + 4096:
        raise Invalid(issue("frame.error.value", "hex"))
    tokens = [t for t in re.split(r"[\s,]+", text.strip()) if t]
    parts: list[str] = []
    for token in tokens:
        if token.lower().startswith("0x"):
            token = token[2:]
        parts.append(token)
    joined = "".join(parts)
    if re.fullmatch(r"[0-9A-Fa-f]*", joined) is None or len(joined) % 2:
        raise Invalid(issue("frame.error.value", "hex"))
    data = bytes.fromhex(joined)
    if len(data) > MAX_FRAME or (not data and (not allow_empty or bool(tokens))):
        raise Invalid(issue("frame.error.size", "hex"))
    return data


def format_hex(data: bytes) -> str:
    return data.hex(" ").upper()


def new_block(kind: str, block_id: str, template_range: tuple[str, str] | None = None) -> Tree:
    if kind not in BLOCK_KINDS or not valid_id(block_id):
        raise Invalid(issue("frame.error.identity", "block"))
    span_from, span_to = template_range or (block_id, block_id)
    block: Tree = {"id": block_id, "kind": kind}
    if kind in ("const", "raw"):
        block["bytes"] = "00"
    elif kind == "field" or kind == "address":
        block.update({"type": "u8", "value": 0})
    elif kind == "length":
        block.update({"size": 1, "range": {"from": span_from, "to": span_to}})
    elif kind == "checksum":
        block.update({"algorithm": "SUM8", "range": {"from": span_from, "to": span_to}})
    elif kind == "bits":
        block.update({"size": 1, "fields": [{"id": "b0", "offset": 0, "width": 8, "value": 0}]})
    return block


def _scope_patch_list(tree: Tree, ctx: LayoutContext) -> list[Tree]:
    return [deepcopy(op) for op in _block_list(_overrides_for_scope(tree, ctx).get("layout"))]


def _project_block(block: Tree) -> Any:
    clean = {k: v for k, v in block.items() if k in KNOWN_BLOCK_KEYS}
    doc: Tree = {
        "protocol": {"id": "p", "name": "p"},
        "defaults": {"layout": {"blocks": [clean]}},
        "commands": [],
    }
    try:
        return Projection().project(doc).blocks[0]
    except (KeyError, TypeError, ValueError, FormatError) as exc:
        raise Invalid(issue("frame.error.patch", str(block.get("id", "")))) from exc


def _order_encoding(tree: Tree, ctx: LayoutContext) -> tuple[str, str]:
    proto = tree.get("protocol", {})
    order = proto.get("byte_order") or "big"
    encoding = proto.get("encoding") or "ascii"
    for _scope, over in _applied_layers(tree, ctx, False)[1:]:
        settings = (over or {}).get("settings", {})
        order = settings.get("byte_order") or order
        encoding = settings.get("encoding") or encoding
    return str(order), str(encoding)


def _field_for_edit(tree: Tree, ctx: LayoutContext, block: Tree) -> Field:
    field = _project_block(block)
    if not isinstance(field, Field):
        raise Invalid(issue("frame.error.patch", str(block.get("id", ""))))
    if isinstance(field.size, Size):
        try:
            count = literal_count(field.size.expr, field.id)
        except FormatError as exc:
            raise Invalid(issue("frame.error.size", field.id)) from exc
        if count is not None:
            field = replace(field, size=count)
    eff = effective_slots(tree, ctx)
    slot = _payload_container(tree, ctx, eff)
    if slot is not None and slot.get("representation", "binary") != "binary":
        if field.representation == "binary":
            field = replace(field, representation=slot["representation"])
    return field


def _locate(tree: Tree, ctx: LayoutContext, key: str) -> tuple[Tree, str, list[Tree], int]:
    eff = effective_slots(tree, ctx)
    payload = _payload_container(tree, ctx, eff)
    command = _command(tree, ctx.command_id)
    if payload is not None and command is not None:
        payload_list = _block_list(command.get("payload"))
        for index, child in enumerate(payload_list):
            if child.get("id") == key:
                return child, "payload", payload_list, index
    slots = list(eff.slots)
    for index, block in enumerate(slots):
        if block.get("id") == key:
            return block, "layout", slots, index
    raise Invalid(issue("frame.error.patch", key))


def _save_items(draft: Draft, ctx: LayoutContext, container: str, items: list[Tree]) -> Draft:
    if container == "payload":
        return draft.change(Row("commands", ctx.command_id), "payload", items)
    if ctx.scope == "protocol":
        return draft.change(Row(), "defaults.layout.blocks", items)
    raise Invalid(issue("frame.error.patch", "layout"))


def _save_ops(draft: Draft, ctx: LayoutContext, ops: list[Tree]) -> Draft:
    return draft.change(scope_row(ctx), "overrides.layout", ops)


def _set_props_with_source(props: Mapping[str, Any], kind: Any) -> dict[str, Any]:
    result = dict(props)
    if kind not in ("field", "address"):
        return result
    if result.get("value") is not None:
        result.setdefault("param", None)
        result.setdefault("expr", None)
        result.setdefault("source", None)
    elif result.get("param") is not None:
        result.setdefault("value", None)
        result.setdefault("expr", None)
    elif result.get("expr") is not None:
        result.setdefault("value", None)
        result.setdefault("param", None)
    return result


def _check_range(tree: Tree, ctx: LayoutContext, key: str, proposed: Tree) -> None:
    rng = _as_tree(proposed.get("range"))
    if rng is None:
        raise Invalid(issue("frame.error.range", key))
    f_id, t_id = rng.get("from"), rng.get("to")
    slot_ids = [str(s["id"]) for s in effective_slots(tree, ctx).slots]
    if (
        not isinstance(f_id, str)
        or not isinstance(t_id, str)
        or f_id not in slot_ids
        or t_id not in slot_ids
        or slot_ids.index(f_id) > slot_ids.index(t_id)
    ):
        raise Invalid(issue("frame.error.range", key))


def _coalesced_replace(ops: list[Tree], key: str, proposed: Tree, after: str | None) -> list[Tree]:
    last_struct = -1
    for i, op in enumerate(ops):
        if op.get("op") in ("remove", "insert") and _op_block_id(op) == key:
            last_struct = i
    pair_pos: int | None = None
    if last_struct > 0:
        prev = ops[last_struct - 1]
        cur_op = ops[last_struct]
        if (
            prev.get("op") == "remove"
            and _op_block_id(prev) == key
            and cur_op.get("op") == "insert"
            and _op_block_id(cur_op) == key
            and _pair_stem(prev) is None
            and _pair_stem(cur_op) is None
        ):
            pair_pos = last_struct
    if pair_pos is not None:
        out: list[Tree] = []
        for i, op in enumerate(ops):
            if i > pair_pos and op.get("op") == "set" and _op_block_id(op) == key:
                continue
            if i == pair_pos:
                updated = dict(op)
                updated["block"] = deepcopy(proposed)
                out.append(updated)
            else:
                out.append(op)
        return out
    first_id, second_id = _two_op_ids(ops)
    ins: Tree = {"id": second_id, "op": "insert", "block": deepcopy(proposed)}
    if after is not None:
        ins["after"] = after
    return [*ops, {"id": first_id, "op": "remove", "block": key}, ins]


def _reset_closure(ops: list[Tree], key: str) -> tuple[set[str], set[str]]:
    pairs = _valid_pairs(ops)
    related_blocks = {key}
    related_pairs: set[str] = set()
    while True:
        next_blocks = set(related_blocks)
        next_pairs = set(related_pairs)
        for stem, idxs in pairs.items():
            if any(_op_block_id(ops[i]) in related_blocks for i in idxs):
                next_pairs.add(stem)
        for stem in next_pairs:
            for i in pairs[stem]:
                bid = _op_block_id(ops[i])
                if bid:
                    next_blocks.add(bid)
        if next_blocks == related_blocks and next_pairs == related_pairs:
            return related_blocks, related_pairs
        related_blocks, related_pairs = next_blocks, next_pairs


def _reset_reanchors(ops: list[Tree], drop: set[int]) -> dict[str, str | None]:
    reanchor: dict[str, str | None] = {}
    for i in drop:
        op = ops[i]
        block = _as_tree(op.get("block"))
        if op.get("op") == "insert" and block is not None:
            ins_id = str(block.get("id", ""))
            if ins_id:
                raw_after = op.get("after")
                reanchor[ins_id] = raw_after if isinstance(raw_after, str) else None
    return reanchor


def _resolved_after(anchor: str, reanchor: Mapping[str, str | None]) -> str | None:
    seen = {anchor}
    while anchor in reanchor:
        value = reanchor[anchor]
        if value is None or value in seen:
            return None
        seen.add(value)
        anchor = value
    return anchor


def _apply_reset_filter(
    ops: list[Tree],
    related_blocks: set[str],
    related_pairs: set[str],
    parent_ids: set[str],
) -> list[Tree] | None:
    pairs = _valid_pairs(ops)
    split_inserts = {
        _op_block_id(ops[i])
        for stem in related_pairs
        for i in pairs.get(stem, ())
        if ops[i].get("op") == "insert"
    }
    last_pair_idx = max((i for stem in related_pairs for i in pairs.get(stem, ())), default=-1)
    local_targets = (related_blocks & parent_ids) | split_inserts
    drop = {
        i
        for i, op in enumerate(ops)
        if _pair_stem(op) in related_pairs
        or _op_block_id(op) in local_targets
        or (i > last_pair_idx and op.get("op") == "set" and _op_block_id(op) in related_blocks)
    }
    if not drop:
        return None
    reanchor = _reset_reanchors(ops, drop)
    kept: list[Tree] = []
    for i, op in enumerate(ops):
        if i in drop:
            continue
        updated = dict(op)
        raw_after = updated.get("after")
        if updated.get("op") in ("insert", "move") and isinstance(raw_after, str):
            target = _resolved_after(raw_after, reanchor)
            if target is None:
                updated.pop("after", None)
            else:
                updated["after"] = target
        kept.append(updated)
    return kept


def _reset_target_ops(tree: Tree, ctx: LayoutContext, key: str) -> list[Tree] | None:
    if ctx.scope == "protocol":
        return None
    parent_ids = {str(b.get("id")) for b in effective_slots(tree, ctx, parent=True).slots}
    ops = _scope_patch_list(tree, ctx)
    if not ops:
        return None
    related_blocks, related_pairs = _reset_closure(ops, key)
    if key not in parent_ids and not related_pairs:
        return None
    return _apply_reset_filter(ops, related_blocks, related_pairs, parent_ids)


def can_reset_block(tree: Tree, ctx: LayoutContext, key: str) -> bool:
    return _reset_target_ops(tree, ctx, key) is not None


def reset_block(draft: Draft, ctx: LayoutContext, key: str) -> Draft | None:
    tree = draft.record(Row())
    kept = _reset_target_ops(tree, ctx, key)
    if kept is None:
        return None
    return _save_ops(draft, ctx, kept)


def set_block_props(
    draft: Draft, ctx: LayoutContext, key: str, props: Mapping[str, Any]
) -> Draft | None:
    if not props or any(k not in PROP_NAMES for k in props):
        raise Invalid(issue("frame.error.patch", key))
    tree = draft.record(Row())
    block, container, items, index = _locate(tree, ctx, key)
    full_props = _set_props_with_source(props, block.get("kind"))
    proposed = deepcopy(block)
    for prop_key, value in full_props.items():
        if value is None:
            proposed.pop(prop_key, None)
        else:
            proposed[prop_key] = deepcopy(value)
    if proposed == block:
        return None
    if "range" in full_props:
        _check_range(tree, ctx, key, proposed)
    if container == "payload" or ctx.scope == "protocol":
        items[index] = proposed
        return _save_items(draft, ctx, container, items)
    needs_replace = any(v is None and k in block for k, v in full_props.items())
    ops = _scope_patch_list(tree, ctx)
    if not needs_replace:
        clean = {k: v for k, v in full_props.items() if v is not None}
        if not clean:
            return None
        return _save_ops(draft, ctx, _coalesced_set(ops, key, clean))
    after = str(items[index - 1]["id"]) if index > 0 else None
    return _save_ops(draft, ctx, _coalesced_replace(ops, key, proposed, after))


def _trace_logical_slice(checked: Checked | None, key: str, expr_field: bool) -> bytes | None:
    if checked is None or checked.frame.issues:
        return None
    stage_name = "computed" if expr_field else "encode"
    snap = next((s for s in checked.frame.stages if s.stage == stage_name), None)
    if snap is None or len(snap.origins) != len(snap.data):
        return None
    data = bytes(
        snap.data[i]
        for i, o in enumerate(snap.origins)
        if o.block == key and o.rule is None and not o.added
    )
    return data or None


def logical_block_bytes(
    tree: Tree, ctx: LayoutContext, key: str, checked: Checked | None = None
) -> bytes:
    block, _, _, _ = _locate(tree, ctx, key)
    kind = block.get("kind")
    if kind in ("const", "raw"):
        return parse_hex(block.get("bytes", ""))
    if kind in ("field", "address"):
        sliced = _trace_logical_slice(checked, key, block.get("expr") is not None)
        if sliced is not None:
            return sliced
        value = block.get("value")
        if value is None or block.get("expr") is not None:
            raise Invalid(issue("frame.error.value", key))
        field = _field_for_edit(tree, ctx, block)
        if field.type in ("bytes", "hex_text") and isinstance(value, str):
            value = bytes.fromhex(value)
        order, encoding = _order_encoding(tree, ctx)
        return encode(field, value, cast(Order, order), encoding)
    raise Invalid(issue("frame.error.patch", key))


def can_to_raw(tree: Tree, ctx: LayoutContext, key: str, checked: Checked | None = None) -> str:
    try:
        block, _, _, _ = _locate(tree, ctx, key)
        if block.get("kind") not in ("field", "address"):
            return "blocks.reason.to_raw"
        logical_block_bytes(tree, ctx, key, checked)
    except Invalid:
        return "blocks.reason.to_raw"
    return ""


def hex_edit(draft: Draft, ctx: LayoutContext, key: str, text: str) -> Draft | None:
    data = parse_hex(text)
    tree = draft.record(Row())
    block, _, _, _ = _locate(tree, ctx, key)
    kind = block.get("kind")
    if kind in ("const", "raw"):
        return set_block_props(draft, ctx, key, {"bytes": format_hex(data)})
    if kind not in ("field", "address"):
        raise Invalid(issue("frame.error.patch", key))
    field = _field_for_edit(tree, ctx, block)
    order, encoding = _order_encoding(tree, ctx)
    value = decode(field, data, order, encoding)  # type: ignore[arg-type]
    tree_value: Any = format_hex(value) if isinstance(value, bytes) else value
    return set_block_props(
        draft, ctx, key, {"value": tree_value, "param": None, "expr": None, "source": None}
    )


def set_value(draft: Draft, ctx: LayoutContext, key: str, value: Value) -> Draft | None:
    tree = draft.record(Row())
    block, _, _, _ = _locate(tree, ctx, key)
    if block.get("kind") not in ("field", "address"):
        raise Invalid(issue("frame.error.patch", key))
    field = _field_for_edit(tree, ctx, block)
    order, encoding = _order_encoding(tree, ctx)
    encode(field, value, order, encoding)  # type: ignore[arg-type]
    tree_value: Any = format_hex(value) if isinstance(value, bytes) else value
    return set_block_props(
        draft, ctx, key, {"value": tree_value, "param": None, "expr": None, "source": None}
    )


def _map_rng(rng: Any, from_map: Mapping[str, str], to_map: Mapping[str, str]) -> Tree | None:
    raw = _as_tree(rng)
    if raw is None:
        return None
    f_id, t_id = raw.get("from"), raw.get("to")
    nf = from_map.get(f_id, f_id) if isinstance(f_id, str) else f_id
    nt = to_map.get(t_id, t_id) if isinstance(t_id, str) else t_id
    if nf == f_id and nt == t_id:
        return None
    out: Tree = dict(raw)
    out["from"], out["to"] = nf, nt
    return out


def _finish_range_patch(
    draft: Draft,
    ctx: LayoutContext,
    ops: list[Tree],
    pair_id: str,
    from_map: Mapping[str, str],
    to_map: Mapping[str, str],
) -> Draft:
    interim = _save_ops(draft, ctx, ops)
    itree = interim.record(Row())
    out_ops = [deepcopy(op) for op in ops]
    stem = pair_id.rsplit("_", 1)[0]
    used = {str(op.get("id", "")) for op in out_ops}
    r_idx = 3
    for slot in effective_slots(itree, ctx).slots:
        mapped = _map_rng(slot.get("range"), from_map, to_map)
        if mapped is not None:
            op_id = f"{stem}_r{r_idx}"
            while op_id in used:
                r_idx += 1
                op_id = f"{stem}_r{r_idx}"
            used.add(op_id)
            r_idx += 1
            out_ops.append(
                {"id": op_id, "op": "set", "block": str(slot["id"]), "props": {"range": mapped}}
            )
    out = _save_ops(draft, ctx, out_ops)
    own_over = _overrides_for_scope(itree, ctx)
    settings = _as_tree(own_over.get("settings"))
    esc = _as_tree(settings.get("escaping")) if settings is not None else None
    if esc is not None:
        mapped_esc = _map_rng(esc.get("range"), from_map, to_map)
        if mapped_esc is not None:
            out = out.change(scope_row(ctx), "overrides.settings.escaping.range", mapped_esc)
    command = _command(itree, ctx.command_id)
    if command is not None and command.get("payload"):
        payload = _block_list(command.get("payload"))
        changed = False
        for child in payload:
            mapped = _map_rng(child.get("range"), from_map, to_map)
            if mapped is not None:
                child["range"] = mapped
                changed = True
        if changed:
            out = out.change(Row("commands", ctx.command_id), "payload", payload)
    return out


def _finish_direct_ranges(
    draft: Draft,
    ctx: LayoutContext,
    container: str,
    items: list[Tree],
    from_map: Mapping[str, str],
    to_map: Mapping[str, str],
) -> Draft:
    for item in items:
        mapped = _map_rng(item.get("range"), from_map, to_map)
        if mapped is not None:
            item["range"] = mapped
    out = _save_items(draft, ctx, container, items)
    if ctx.scope == "protocol":
        tree = out.record(Row())
        defaults = _as_tree(tree.get("defaults")) or {}
        esc = _as_tree(defaults.get("escaping"))
        if esc is not None:
            mapped_esc = _map_rng(esc.get("range"), from_map, to_map)
            if mapped_esc is not None:
                out = out.change(Row(), "defaults.escaping.range", mapped_esc)
    return out


def split_block(
    draft: Draft, ctx: LayoutContext, key: str, offset: int, new_id: str | None = None
) -> Draft:
    tree = draft.record(Row())
    block, container, items, index = _locate(tree, ctx, key)
    reason = can_split(block, container, ctx.scope)
    if reason:
        raise Invalid(
            issue("frame.error.size" if reason.endswith("small") else "frame.error.patch", key)
        )
    data = parse_hex(block.get("bytes", ""))
    bounded(offset, key, 1, len(data) - 1)
    taken = (
        {it.key for it in visual_items(tree, ctx, expand_payload=False)}
        | {b.get("id") for b in tree.get("defaults", {}).get("layout", {}).get("blocks", ())}
        | {c.get("id") for c in (_command(tree, ctx.command_id) or {}).get("payload", ())}
    )
    right_id = new_id if new_id is not None else unique_id(taken, f"{key}_2")
    if not valid_id(right_id) or right_id in taken:
        raise Invalid(issue("frame.error.identity", right_id))
    right = deepcopy(block)
    right.update({"id": right_id, "bytes": format_hex(data[offset:])})
    from_map: dict[str, str] = {}
    to_map = {key: right_id}
    if container == "payload" or ctx.scope == "protocol":
        new_left = deepcopy(block)
        new_left["bytes"] = format_hex(data[:offset])
        items[index] = new_left
        items.insert(index + 1, right)
        return _finish_direct_ranges(draft, ctx, container, items, from_map, to_map)
    ops = _scope_patch_list(tree, ctx)
    first_id, second_id = _pair_ids(ops, "sp")
    ops.extend(
        [
            {
                "id": first_id,
                "op": "set",
                "block": key,
                "props": {"bytes": format_hex(data[:offset])},
            },
            {"id": second_id, "op": "insert", "block": right, "after": key},
        ]
    )
    return _finish_range_patch(draft, ctx, ops, first_id, from_map, to_map)


def merge_blocks(draft: Draft, ctx: LayoutContext, key: str, right_key: str | None = None) -> Draft:
    tree = draft.record(Row())
    block, container, items, index = _locate(tree, ctx, key)
    r_index = (
        index + 1
        if right_key is None
        else next((i for i, b in enumerate(items) if b.get("id") == right_key), -1)
    )
    right = items[r_index] if 0 <= r_index < len(items) else None
    reason = can_merge(block, right, container, ctx.scope, r_index == index + 1)
    if reason or right is None or not isinstance(right.get("id"), str):
        raise Invalid(issue("frame.error.patch", key))
    r_id = str(right["id"])
    a = parse_hex(block.get("bytes", ""))
    b = parse_hex(right.get("bytes", ""))
    combined = format_hex(a + b)
    ref_map = {r_id: key}
    if container == "payload" or ctx.scope == "protocol":
        merged = deepcopy(block)
        merged["bytes"] = combined
        items[index] = merged
        del items[r_index]
        return _finish_direct_ranges(draft, ctx, container, items, ref_map, ref_map)
    ops = _scope_patch_list(tree, ctx)
    first_id, second_id = _pair_ids(ops, "mg")
    ops.extend(
        [
            {"id": first_id, "op": "set", "block": key, "props": {"bytes": combined}},
            {"id": second_id, "op": "remove", "block": r_id},
        ]
    )
    return _finish_range_patch(draft, ctx, ops, first_id, ref_map, ref_map)


def resize_block(
    draft: Draft, ctx: LayoutContext, key: str, size: int, fill: int = 0
) -> Draft | None:
    tree = draft.record(Row())
    block, container, _, _ = _locate(tree, ctx, key)
    kind = block.get("kind")
    if container == "payload" and ctx.scope != "command":
        raise Invalid(issue("frame.error.patch", key))
    if kind in ("const", "raw"):
        bounded(size, key, 0, MAX_FRAME)
        bounded(fill, key, 0, 255)
        data = parse_hex(block.get("bytes", ""))[:size].ljust(size, bytes([fill]))
        return set_block_props(draft, ctx, key, {"bytes": format_hex(data)})
    if kind == "length":
        if size not in DEFAULT_SIZES:
            raise Invalid(issue("frame.error.size", key))
        return set_block_props(draft, ctx, key, {"size": size})
    raise Invalid(issue("frame.error.patch", key))


def to_raw_block(draft: Draft, ctx: LayoutContext, key: str, data: bytes) -> Draft:
    tree = draft.record(Row())
    block, container, items, index = _locate(tree, ctx, key)
    if block.get("kind") not in ("field", "address"):
        raise Invalid(issue("frame.error.patch", key))
    eff = effective_slots(tree, ctx)
    slot = _payload_container(tree, ctx, eff)
    raw_data = data
    if slot is not None and slot.get("representation", "binary") != "binary":
        value = decode(Field(key, "bytes", representation=slot["representation"]), data)
        if not isinstance(value, bytes):
            raise Invalid(issue("frame.error.value", key))
        raw_data = value
    raw: Tree = {k: deepcopy(v) for k, v in block.items() if k not in KNOWN_BLOCK_KEYS}
    raw.update({"id": key, "kind": "raw", "bytes": format_hex(raw_data)})
    if block.get("enabled", True) is False:
        raw["enabled"] = False
    if container == "payload" or ctx.scope == "protocol":
        items[index] = raw
        return _save_items(draft, ctx, container, items)
    ops = _scope_patch_list(tree, ctx)
    after = str(items[index - 1]["id"]) if index > 0 else None
    first, second = _two_op_ids(ops)
    ins: Tree = {"id": second, "op": "insert", "block": raw}
    if after is not None:
        ins["after"] = after
    ops.extend([{"id": first, "op": "remove", "block": key}, ins])
    return _save_ops(draft, ctx, ops)


def _neighbor_range(slots: list[Tree], after_key: str | None, own_id: str) -> tuple[str, str]:
    ids = [str(s["id"]) for s in slots]
    anchor = (
        after_key
        if after_key in ids and after_key != own_id
        else next((i for i in ids if i != own_id), own_id)
    )
    return anchor, anchor


def _all_block_ids(tree: Tree, ctx: LayoutContext) -> set[str]:
    taken = {str(b.get("id")) for b in effective_slots(tree, ctx).slots}
    for cmd in _records(tree, "commands"):
        for b in _block_list(cmd.get("payload")):
            taken.add(str(b.get("id")))
    return taken


def _prepare_insert_block(
    tree: Tree,
    ctx: LayoutContext,
    kind: str,
    after_key: str | None,
    block_id: str | None,
    tree_block: Tree | None,
) -> Tree:
    taken = _all_block_ids(tree, ctx)
    if block_id is not None:
        bid = block_id
    elif tree_block is not None and isinstance(tree_block.get("id"), str):
        bid = str(tree_block["id"])
    else:
        bid = unique_id(taken, kind)
    if not valid_id(bid) or bid in taken:
        raise Invalid(issue("frame.error.identity", bid))
    block = (
        deepcopy(tree_block)
        if tree_block is not None
        else new_block(
            kind, bid, _neighbor_range(list(effective_slots(tree, ctx).slots), after_key, bid)
        )
    )
    block["id"] = bid
    block_kind = block.get("kind")
    if block_kind not in BLOCK_KINDS:
        raise Invalid(issue("frame.error.patch", bid))
    _project_block(block)
    enabled_kinds = [
        s.get("kind") for s in effective_slots(tree, ctx).slots if s.get("enabled", True)
    ]
    if block_kind in ("code", "payload") and block_kind in enabled_kinds:
        raise Invalid(issue("frame.error.payload", bid))
    return block


def _insert_payload_block(
    draft: Draft,
    command: Tree,
    command_id: str,
    block: Tree,
    after_key: str | None,
    payload_ids: set[Any],
) -> tuple[Draft, str]:
    new_payload = _block_list(command.get("payload"))
    pos = len(new_payload)
    if after_key in payload_ids:
        pos = next(i for i, b in enumerate(new_payload) if b.get("id") == after_key) + 1
    new_payload.insert(pos, block)
    return draft.change(Row("commands", command_id), "payload", new_payload), str(block["id"])


def insert_block(
    draft: Draft,
    ctx: LayoutContext,
    kind: str,
    after_key: str | None = None,
    *,
    block_id: str | None = None,
    into_payload: bool = False,
    tree_block: Tree | None = None,
) -> tuple[Draft, str]:
    tree = draft.record(Row())
    block = _prepare_insert_block(tree, ctx, kind, after_key, block_id, tree_block)
    bid = str(block["id"])
    eff = effective_slots(tree, ctx)
    command = _command(tree, ctx.command_id)
    payload_ids: set[Any] = (
        {str(c.get("id")) for c in _block_list(command.get("payload"))} if command else set()
    )
    if into_payload and (ctx.scope != "command" or command is None):
        raise Invalid(issue("frame.error.patch", bid))
    if (
        ctx.scope == "command"
        and command is not None
        and (into_payload or after_key in payload_ids)
    ):
        return _insert_payload_block(draft, command, ctx.command_id, block, after_key, payload_ids)

    slot_ids = [str(s["id"]) for s in eff.slots]
    if after_key is not None and after_key not in slot_ids:
        raise Invalid(issue("frame.error.patch", str(after_key)))
    if ctx.scope == "protocol":
        new_slots = [deepcopy(s) for s in eff.slots]
        new_slots.insert(0 if after_key is None else slot_ids.index(after_key) + 1, block)
        return draft.change(Row(), "defaults.layout.blocks", new_slots), bid
    ops = _scope_patch_list(tree, ctx)
    ins: Tree = {"id": _op_id(ops), "op": "insert", "block": block}
    if after_key is not None:
        ins["after"] = after_key
    ops.append(ins)
    return _save_ops(draft, ctx, ops), bid


def remove_block(draft: Draft, ctx: LayoutContext, key: str) -> Draft:
    tree = draft.record(Row())
    _, container, items, index = _locate(tree, ctx, key)
    del items[index]
    if container == "payload" or ctx.scope == "protocol":
        return _save_items(draft, ctx, container, items)
    ops = _scope_patch_list(tree, ctx)
    ops.append({"id": _op_id(ops), "op": "remove", "block": key})
    return _save_ops(draft, ctx, ops)


def move_block(draft: Draft, ctx: LayoutContext, key: str, before_key: str | None) -> Draft | None:
    tree = draft.record(Row())
    items = list(visual_items(tree, ctx))
    keys = [it.key for it in items]
    if key not in keys:
        raise Invalid(issue("frame.error.patch", key))
    if before_key == key:
        return None
    if before_key is not None and before_key not in keys:
        raise Invalid(issue("frame.error.patch", str(before_key)))
    dragged = items[keys.index(key)]
    remaining = [it for it in items if it.key != key]
    pos = len(remaining) if before_key is None else [it.key for it in remaining].index(before_key)

    if dragged.container == "payload":
        command = _command(tree, ctx.command_id)
        assert command is not None
        orig = _block_list(command.get("payload"))
        old_index = next(i for i, b in enumerate(orig) if b.get("id") == key)
        p_pos = sum(1 for it in remaining[:pos] if it.container == "payload")
        item = orig.pop(old_index)
        orig.insert(p_pos, item)
        old_ids = [b["id"] for b in command["payload"]]
        if [b["id"] for b in orig] == old_ids:
            return None
        return draft.change(Row("commands", ctx.command_id), "payload", orig)

    eff = effective_slots(tree, ctx)
    slot_ids = [str(s["id"]) for s in eff.slots]
    preceding_slots = [it.slot_id for it in remaining[:pos]]
    after = preceding_slots[-1] if preceding_slots else None
    rest_slots = slot_ids.copy()
    rest_slots.remove(key)
    new_order = list(rest_slots)
    new_order.insert(0 if after is None else rest_slots.index(after) + 1, key)
    if new_order == slot_ids:
        return None
    if ctx.scope == "protocol":
        by_id = {str(s["id"]): s for s in eff.slots}
        return draft.change(Row(), "defaults.layout.blocks", [by_id[i] for i in new_order])
    ops = _scope_patch_list(tree, ctx)
    mv: Tree = {"id": _op_id(ops), "op": "move", "block": key}
    if after is not None:
        mv["after"] = after
    ops.append(mv)
    return _save_ops(draft, ctx, ops)


def _all_rule_ids(tree: Tree) -> set[str]:
    rules = _block_list((_as_tree(tree.get("defaults")) or {}).get("rules"))
    ids: set[str] = {str(r.get("id")) for r in rules}
    for section in ("groups", "commands", "variants"):
        for record in _records(tree, section):
            for r in _block_list(_overrides(record).get("rules")):
                ids.add(str(r.get("id")))
    return ids


def set_byte_rule(
    draft: Draft,
    ctx: LayoutContext,
    index: int,
    value: int,
    stage: str = "logical",
    mask: int = 255,
) -> Draft | None:
    if type(index) is not int or not -MAX_FRAME <= index <= MAX_FRAME:
        raise Invalid(issue("frame.error.size", "rules"))
    if (
        type(value) is not int
        or not 0 <= value <= 255
        or type(mask) is not int
        or not 0 <= mask <= 255
    ):
        raise Invalid(issue("frame.error.value", "rules"))
    if stage not in RULE_STAGES:
        raise Invalid(issue("frame.error.value", "rules"))
    tree = draft.record(Row())
    if ctx.scope == "protocol":
        path = "defaults.rules"
        rules = [deepcopy(r) for r in _block_list(tree.get("defaults", {}).get("rules"))]
    else:
        path = "overrides.rules"
        rules = [deepcopy(r) for r in _block_list(_overrides_for_scope(tree, ctx).get("rules"))]
    target = next(
        (
            r
            for r in rules
            if r.get("op") == "set"
            and r.get("stage", "logical") == stage
            and r.get("index") == index
        ),
        None,
    )
    if target is None:
        candidate: Tree = {
            "id": unique_id(_all_rule_ids(tree), "byte"),
            "stage": stage,
            "op": "set",
            "index": index,
            "value": f"{value:02X}",
        }
        rules.append(candidate)
    else:
        candidate = deepcopy(target)
        candidate["value"] = f"{value:02X}"
        rules[rules.index(target)] = candidate
    if mask != 255:
        candidate["mask"] = f"{mask:02X}"
    else:
        candidate.pop("mask", None)
    original_rules = (
        tree.get("defaults", {}).get("rules", ())
        if ctx.scope == "protocol"
        else _overrides_for_scope(tree, ctx).get("rules", ())
    )
    if [deepcopy(r) for r in original_rules] == rules:
        return None
    return draft.change(Row() if ctx.scope == "protocol" else scope_row(ctx), path, rules)


def remove_byte_rule(draft: Draft, ctx: LayoutContext, rule_id: str) -> Draft | None:
    tree = draft.record(Row())
    here = LayoutContext(ctx.command_id, ctx.group_id, ctx.scope, ctx.variant)
    if here.scope == "protocol":
        defaults = _as_tree(tree.get("defaults")) or {}
        rules = [deepcopy(r) for r in _block_list(defaults.get("rules"))]
        kept = [r for r in rules if r.get("id") != rule_id]
        if len(kept) == len(rules):
            return None
        return draft.change(Row(), "defaults.rules", kept)
    if here.scope not in ("group", "command"):
        return None
    row = scope_row(here)
    over = _overrides_for_scope(tree, here)
    rules = [deepcopy(r) for r in _block_list(over.get("rules"))]
    if any(r.get("id") == rule_id for r in rules):
        kept = [r for r in rules if r.get("id") != rule_id]
        return draft.change(row, "overrides.rules", kept)
    raw_disabled = over.get("disable_rules")
    disabled = (
        [x for x in cast("list[object]", raw_disabled) if isinstance(x, str)]
        if isinstance(raw_disabled, list)
        else []
    )
    if rule_id in disabled:
        return None
    if not any(r.id == rule_id for r in byte_rule_rows(tree, here)):
        return None
    return draft.change(row, "overrides.disable_rules", [*disabled, rule_id])


def detach_layout(draft: Draft, ctx: LayoutContext) -> Draft | None:
    if ctx.scope == "protocol":
        return None
    tree = draft.record(Row())
    if _overrides_for_scope(tree, ctx).get("detached_layout") is not None:
        return None
    slots = effective_slots(tree, ctx).slots
    row = scope_row(ctx)
    first = draft.change(row, "overrides.detached_layout", {"blocks": list(slots)})
    return first.change(row, "overrides.layout", [])


def parse_typed_value(type_name: str, text: str) -> Value:
    """Parse typed editor text into a domain value; decimal separator is always a dot."""
    t = text.strip()
    value: Value
    if type_name in {f"{s}{n * 8}" for n in range(1, 9) for s in "ui"}:
        if re.fullmatch(r"-?0[xX][0-9a-fA-F]+", t):
            value = int(t, 16)
        elif re.fullmatch(r"-?[0-9]+", t):
            value = int(t, 10)
        else:
            raise Invalid(issue("frame.error.value", "value"))
    elif type_name in ("f32", "f64"):
        if not re.fullmatch(r"-?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", t):
            raise Invalid(issue("frame.error.value", "value"))
        number = float(t)
        if not math.isfinite(number):
            raise Invalid(issue("frame.error.value", "value"))
        value = number
    elif type_name == "bcd":
        if re.fullmatch(r"[0-9]+", t) is None:
            raise Invalid(issue("frame.error.value", "value"))
        value = int(t)
    elif type_name in ("ascii", "text"):
        value = text
    elif type_name in ("bytes", "hex_text"):
        value = parse_hex(text)
    else:
        raise Invalid(issue("frame.error.value", "type"))
    return value


@dataclass(frozen=True, slots=True)
class ByteRuleRow:
    id: str
    op: str
    stage: str
    index: int
    scope: str
    owner_block: str
    value: int | None
    mask: int | None
    count: int
    data: str
    out_of_range: bool
    retargeted: bool


def byte_rule_rows(
    tree: Tree, ctx: LayoutContext, checked: Checked | None = None
) -> tuple[ByteRuleRow, ...]:
    from protobench_frames.frame.builder import build
    from protobench_frames.resolve.resolver import resolve

    try:
        protocol = Projection().project(tree)
        resolved = resolve(protocol, ctx.command_id, variant=ctx.variant)
    except Exception:
        return _raw_rule_rows(tree, ctx, checked)
    frame = checked.frame if checked is not None else None
    snapshots = {snap.stage: snap for snap in frame.stages} if frame is not None else {}
    issues = (tuple(frame.issues) if frame is not None else ()) + (
        tuple(checked.issues) if checked is not None else ()
    )
    base_proto = replace(
        protocol,
        groups=(),
        variants=None,
        rules=(),
        commands=tuple(
            replace(
                c,
                group=None,
                overrides=Overrides(layout=(), detached_layout=None, rules=()),
            )
            for c in protocol.commands
        ),
    )
    base_snaps = {}
    if resolved.rules:
        try:
            base_built = build(resolve(base_proto, ctx.command_id), trace=True)
            base_snaps = {snap.stage: snap for snap in base_built.stages}
        except Exception:
            base_snaps = {}

    def owner_at(snap: Snapshot | None, rule: ByteRule) -> tuple[str, bool]:
        if snap is None:
            return "", False
        data = snap.data
        origins = snap.origins
        n = len(data)
        points = n + (1 if isinstance(rule, InsertBytes) else 0)
        if points <= 0 or not -points <= rule.index < points:
            return "", False
        pos = rule.index % points
        if isinstance(rule, RemoveBytes) and pos + rule.count > n:
            return "", False
        if not origins or pos >= len(origins):
            return "", True
        return origins[pos].block, True

    rows: list[ByteRuleRow] = []
    for rule in resolved.rules:
        owner, in_range = owner_at(snapshots.get(rule.stage), rule)
        bad_issue = any(
            p.code == "frame.error.size" and (p.path == rule.id or p.path.endswith("." + rule.id))
            for p in issues
        )
        out = (not in_range and rule.stage in snapshots) or bad_issue
        base_owner, base_ok = owner_at(base_snaps.get(rule.stage), rule)
        retargeted = bool(owner and base_ok and owner != base_owner)
        value: int | None = None
        mask: int | None = None
        if isinstance(rule, SetByte):
            op, value, mask, count, data_hex = "set", rule.value, rule.mask, 1, ""
        elif isinstance(rule, InsertBytes):
            op = "insert"
            count, data_hex = len(rule.data), rule.data.hex(" ").upper()
        else:
            op, value, mask, count, data_hex = "remove", None, None, rule.count, ""
        rows.append(
            ByteRuleRow(
                rule.id,
                op,
                rule.stage,
                rule.index,
                resolved.provenance.get("rules." + rule.id, "protocol"),
                owner,
                value,
                mask,
                count,
                data_hex,
                out,
                retargeted,
            )
        )
    return tuple(rows)


def _raw_hex_int(item: Tree, key: str, default: int) -> int:
    val = item.get(key)
    if type(val) is int:
        return val
    if isinstance(val, str):
        try:
            return int(val.replace(" ", ""), 16)
        except ValueError:
            return default
    return default


def _raw_rule_row(scope: str, item: Tree) -> ByteRuleRow:
    raw_index = item.get("index", 0)
    index = raw_index if type(raw_index) is int else 0
    raw_op = item.get("op")
    op = raw_op if raw_op in ("set", "insert", "remove") else "set"
    value = _raw_hex_int(item, "value", 0) if op == "set" else None
    mask = _raw_hex_int(item, "mask", 255) if op == "set" else None
    raw_count = item.get("count", 1)
    count = raw_count if type(raw_count) is int else 1
    data_hex = str(item.get("bytes", "")).upper() if op == "insert" else ""
    return ByteRuleRow(
        str(item.get("id", "")),
        op,
        str(item.get("stage", "logical")),
        index,
        scope,
        "",
        value,
        mask,
        count,
        data_hex,
        False,
        False,
    )


def _raw_rule_rows(
    tree: Tree, ctx: LayoutContext, checked: Checked | None
) -> tuple[ByteRuleRow, ...]:
    """Keep invalid rule records visible while an intermediate draft is not projectable."""
    defaults = tree.get("defaults")
    layers: list[tuple[str, Tree]] = [("protocol", defaults if isinstance(defaults, dict) else {})]
    for sec, ident, scope in (
        ("variants", ctx.variant, "variant"),
        ("groups", ctx.group_id, "group"),
        ("commands", ctx.command_id, "command"),
    ):
        if ident:
            rec = next((r for r in _records(tree, sec) if r.get("id") == ident), None)
            layers.append((scope, _overrides(rec)))
    disabled: set[str] = set()
    for _scope, rec in layers:
        raw_dis = rec.get("disable_rules")
        if isinstance(raw_dis, list):
            disabled.update(x for x in cast("list[object]", raw_dis) if isinstance(x, str))
    records: list[tuple[str, Tree]] = []
    seen: set[str] = set()
    for scope, rec in layers:
        for item in _block_list(rec.get("rules")):
            rid = str(item.get("id"))
            if rid not in disabled and rid not in seen:
                seen.add(rid)
                records.append((scope, item))
    issues = (tuple(checked.frame.issues) if checked and checked.frame else ()) + (
        tuple(checked.issues) if checked else ()
    )
    rows: list[ByteRuleRow] = []
    for scope, item in records:
        row = _raw_rule_row(scope, item)
        bad = any(
            p.code == "frame.error.size" and (p.path == row.id or p.path.endswith("." + row.id))
            for p in issues
        )
        rows.append(replace(row, out_of_range=bad))
    return tuple(rows)
