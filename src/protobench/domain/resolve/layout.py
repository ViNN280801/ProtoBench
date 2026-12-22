"""Apply ordered layout operations. A bad edit never partially changes the layout."""

from __future__ import annotations

import re
from dataclasses import fields, replace
from types import UnionType
from typing import Any, Literal, TypeAliasType, cast, get_args, get_origin, get_type_hints

from protobench.domain.model.layout import (
    BitField,
    Block,
    Field,
    PatchLiteral,
    Insert,
    Move,
    Operation,
    Remove,
    Set,
)
from protobench.domain.validation import Issue, issue


def valid_id(name: str) -> bool:
    return re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name) is not None


def _editable(cls: type[Block]) -> dict[str, object]:
    hints = get_type_hints(cls)
    return {f.name: hints[f.name] for f in fields(cls) if f.name != "id"}


def _matches(value: object, hint: object) -> bool:
    if isinstance(hint, TypeAliasType):
        return _matches(value, hint.__value__)
    if get_origin(hint) is Literal:
        return value in get_args(hint)
    if get_origin(hint) is UnionType:
        return any(_matches(value, h) for h in get_args(hint))
    if get_origin(hint) is tuple:
        return isinstance(value, tuple) and all(
            isinstance(v, BitField) for v in cast(tuple[object, ...], value)
        )
    return isinstance(hint, type) and type(value) is hint


class Layout:
    """One mutable working copy, never shared between resolutions."""

    def __init__(self, blocks: tuple[Block, ...], scope: str, path: str):
        self.blocks = list(blocks)
        self.path = path
        self.provenance = {b.id: scope for b in blocks}
        self.issues: list[Issue] = []
        if len(self.provenance) != len(blocks) or any(not valid_id(b.id) for b in blocks):
            self.issues.append(issue("frame.error.identity", path))

    def apply(self, operations: tuple[Operation, ...], scope: str) -> None:
        seen: set[str] = set()
        for op in operations:
            path = f"{scope}.{self.path}.{op.id}"
            if not valid_id(op.id) or op.id in seen:
                self.issues.append(issue("frame.error.identity", path))
            elif not self._apply(op, scope):
                self.issues.append(issue("frame.error.patch", path))
            seen.add(op.id)

    def _apply(self, op: Operation, scope: str) -> bool:
        ids = [b.id for b in self.blocks]
        if isinstance(op, Insert):
            if not valid_id(op.block.id) or op.block.id in ids:
                return False
            block = op.block
        elif op.block in ids:
            index = ids.index(op.block)
            block = self.blocks[index]
            if isinstance(op, Set):
                return self._change(index, block, op, scope)
            if isinstance(op, Remove):
                del self.blocks[index]
                self.provenance = {
                    k: v for k, v in self.provenance.items() if k.split(".")[0] != op.block
                }
                return True
        else:
            return False
        if op.after is not None and (op.after == block.id or op.after not in ids):
            return False
        if isinstance(op, Move):
            self.blocks.remove(block)
            ids.remove(block.id)
        else:
            self.provenance[block.id] = scope
        self.blocks.insert(0 if op.after is None else ids.index(op.after) + 1, block)
        return True

    def _change(self, index: int, block: Block, op: Set, scope: str) -> bool:
        props: dict[str, Any] = dict(op.props)
        value = props.get("value")
        if isinstance(value, PatchLiteral) and isinstance(block, Field):
            try:
                props["value"] = value.resolve(props.get("type", block.type))
            except ValueError:
                return False
        hints = _editable(type(block))
        if len(props) != len(op.props) or not props:
            return False
        if any(k not in hints or not _matches(v, hints[k]) for k, v in props.items()):
            return False
        self.blocks[index] = replace(block, **props)
        for key in props:
            self.provenance[f"{block.id}.{key}"] = scope
        return True
